import os
import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

db_fd, test_db_path = tempfile.mkstemp(suffix=".db")
os.close(db_fd)
os.environ["SUARAKU_DB"] = test_db_path

from fastapi.testclient import TestClient
import main


def tearDownModule():
    if os.path.exists(test_db_path):
        os.remove(test_db_path)


class RegistrationTrialTests(unittest.TestCase):
    def test_midtrans_rejects_non_sandbox_server_key(self):
        with patch.dict(os.environ, {"MIDTRANS_SERVER_KEY": "Mid-server-live-test-key"}):
            with self.assertRaises(main.HTTPException) as error:
                main.midtrans_server_key()
        self.assertEqual(error.exception.status_code, 503)

    def test_new_account_is_not_premium_until_payment(self):
        client = TestClient(main.app)
        response = client.post(
            "/auth/register",
            data={
                "name": "Trial User",
                "email": "trial@example.test",
                "password": "secure-password",
            },
        )

        self.assertEqual(response.status_code, 200)
        user = response.json()["user"]
        self.assertFalse(user["premium"])
        self.assertIsNone(user["premium_until"])

        duplicate = client.post(
            "/auth/register",
            data={
                "name": "Trial User",
                "email": "trial@example.test",
                "password": "secure-password",
            },
        )
        self.assertEqual(duplicate.status_code, 409)

        with main.db() as conn:
            payments = conn.execute(
                "SELECT plan, amount, status FROM payments WHERE user_id=?",
                (user["id"],),
            ).fetchall()
        self.assertEqual(payments, [])

    def test_nonpremium_user_cannot_use_rvc_convert_or_live(self):
        client = TestClient(main.app)
        response = client.post(
            "/auth/register",
            data={
                "name": "Free User",
                "email": "free-rvc@example.test",
                "password": "secure-password",
            },
        )
        self.assertEqual(response.status_code, 200)
        token = response.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        conversion = client.post(
            "/convert",
            data={"model_id": "demo"},
            files={"audio": ("input.wav", b"audio", "audio/wav")},
            headers=headers,
        )
        self.assertEqual(conversion.status_code, 403)
        self.assertIn("Premium", conversion.json()["detail"])

        with client.websocket_connect("/live") as websocket:
            websocket.send_json({"access_token": token, "model_id": "demo"})
            live_error = websocket.receive_json()
        self.assertEqual(live_error["type"], "error")
        self.assertIn("Premium", live_error["message"])

    def create_user_and_payment(self, email):
        client = TestClient(main.app)
        user_response = client.post(
            "/auth/register",
            data={"name": "Sandbox User", "email": email, "password": "secure-password"},
        )
        self.assertEqual(user_response.status_code, 200)
        token = user_response.json()["token"]
        with patch.dict(os.environ, {
            "MIDTRANS_SERVER_KEY": "SB-Mid-server-sandbox-test-key",
            "SUARAKU_FRONTEND_URL": "https://suaraku.example",
        }):
            with patch.object(main, "midtrans_request", return_value={
                "redirect_url": "https://app.sandbox.midtrans.com/snap/v2/vtweb/test-token",
            }):
                payment_response = client.post(
                    "/payments/midtrans/create",
                    data={"months": "1"},
                    headers={"Authorization": f"Bearer {token}"},
                )
        self.assertEqual(payment_response.status_code, 201)
        return client, token, user_response.json()["user"], payment_response.json()["order_id"]

    def test_midtrans_checkout_enables_selected_sandbox_payment_method(self):
        for payment_method in ("qris", "gopay", "bank_transfer"):
            with self.subTest(payment_method=payment_method):
                client = TestClient(main.app)
                user_response = client.post(
                    "/auth/register",
                    data={
                        "name": "Sandbox User",
                        "email": f"{payment_method}@example.test",
                        "password": "secure-password",
                    },
                )
                token = user_response.json()["token"]
                with patch.dict(os.environ, {
                    "MIDTRANS_SERVER_KEY": "SB-Mid-server-sandbox-test-key",
                    "SUARAKU_FRONTEND_URL": "https://suaraku.example",
                }):
                    with patch.object(main, "midtrans_request", return_value={
                        "redirect_url": "https://app.sandbox.midtrans.com/snap/v2/vtweb/test-token",
                    }) as request:
                        response = client.post(
                            "/payments/midtrans/create",
                            data={"months": "1", "payment_method": payment_method},
                            headers={"Authorization": f"Bearer {token}"},
                        )

                self.assertEqual(response.status_code, 201)
                payload = request.call_args.args[2]
                self.assertEqual(payload["enabled_payments"], [payment_method])
                self.assertIn(
                    f"order_id={response.json()['order_id']}",
                    payload["callbacks"]["finish"],
                )

    def test_midtrans_checkout_rejects_unsupported_payment_method(self):
        client = TestClient(main.app)
        user_response = client.post(
            "/auth/register",
            data={
                "name": "Sandbox User",
                "email": "unsupported-method@example.test",
                "password": "secure-password",
            },
        )
        response = client.post(
            "/payments/midtrans/create",
            data={"months": "1", "payment_method": "credit_card"},
            headers={"Authorization": f"Bearer {user_response.json()['token']}"},
        )
        self.assertEqual(response.status_code, 400)

    def test_midtrans_core_charge_returns_qr_for_qris_and_gopay(self):
        for payment_type in ("qris", "gopay"):
            with self.subTest(payment_type=payment_type):
                client = TestClient(main.app)
                user_response = client.post(
                    "/auth/register",
                    data={
                        "name": "Sandbox User",
                        "email": f"charge-{payment_type}@example.test",
                        "password": "secure-password",
                    },
                )
                token = user_response.json()["token"]
                result = {
                    "status_code": "201",
                    "expiry_time": "2026-12-06 22:00:00",
                    "actions": [
                        {
                            "name": "generate-qr-code",
                            "url": "https://api.sandbox.midtrans.com/v2/test/qr-code",
                        },
                        {
                            "name": "deeplink-redirect",
                            "url": "https://simulator.sandbox.midtrans.com/gopay",
                        },
                    ],
                }
                with patch.dict(os.environ, {
                    "MIDTRANS_SERVER_KEY": "SB-Mid-server-sandbox-test-key",
                    "SUARAKU_FRONTEND_URL": "https://suaraku.example",
                }):
                    with patch.object(main, "midtrans_request", return_value=result) as request:
                        with patch.object(
                            main,
                            "midtrans_qr_data_url",
                            return_value="data:image/png;base64,dGVzdA==",
                        ):
                            response = client.post(
                                "/payments/midtrans/charge",
                                data={"months": "1", "payment_type": payment_type},
                                headers={"Authorization": f"Bearer {token}"},
                            )

                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.json()["payment_type"], payment_type)
                self.assertEqual(response.json()["amount"], 49000)
                self.assertEqual(
                    response.json()["qr_data_url"],
                    "data:image/png;base64,dGVzdA==",
                )
                self.assertEqual(request.call_args.args[1], "/v2/charge")
                payload = request.call_args.args[2]
                self.assertEqual(payload["payment_type"], payment_type)
                self.assertEqual(payload["transaction_details"]["gross_amount"], 49000)
                if payment_type == "qris":
                    self.assertEqual(payload["qris"], {"acquirer": "gopay"})
                else:
                    self.assertTrue(payload["gopay"]["callback_url"].startswith(
                        "https://suaraku.example/#/langganan?order_id="
                    ))

    def test_midtrans_gopay_charge_can_use_deeplink_without_qr(self):
        client = TestClient(main.app)
        user_response = client.post(
            "/auth/register",
            data={
                "name": "Sandbox User",
                "email": "gopay-deeplink@example.test",
                "password": "secure-password",
            },
        )
        with patch.dict(os.environ, {
            "MIDTRANS_SERVER_KEY": "SB-Mid-server-sandbox-test-key",
        }):
            with patch.object(main, "midtrans_request", return_value={
                "status_code": "201",
                "actions": [{
                    "name": "deeplink-redirect",
                    "url": "https://simulator.sandbox.midtrans.com/gopay",
                }],
            }):
                response = client.post(
                    "/payments/midtrans/charge",
                    data={"months": "1", "payment_type": "gopay"},
                    headers={"Authorization": f"Bearer {user_response.json()['token']}"},
                )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["qr_data_url"], "")
        self.assertEqual(
            response.json()["deeplink_url"],
            "https://simulator.sandbox.midtrans.com/gopay",
        )

    def test_midtrans_payment_stays_pending_until_verified_and_is_idempotent(self):
        client, token, user, order_id = self.create_user_and_payment(
            "sandbox-payment@example.test"
        )
        with main.db() as conn:
            payment = conn.execute(
                "SELECT status, amount, provider FROM payments WHERE order_id=?",
                (order_id,),
            ).fetchone()
        self.assertEqual(tuple(payment), ("pending", 49000, "midtrans"))
        account_before_payment = client.get(
            "/auth/account",
            headers={"Authorization": f"Bearer {token}"},
        ).json()
        self.assertFalse(account_before_payment["premium"])
        self.assertIsNone(account_before_payment["premium_until"])

        payload = {
            "order_id": order_id,
            "status_code": "200",
            "gross_amount": "49000.00",
        }
        server_key = "SB-Mid-server-sandbox-test-key"
        payload["signature_key"] = hashlib.sha512(
            f"{order_id}20049000.00{server_key}".encode("utf-8")
        ).hexdigest()
        verified_status = {
            "order_id": order_id,
            "currency": "IDR",
            "gross_amount": "49000.00",
            "transaction_status": "settlement",
            "fraud_status": "accept",
        }

        with patch.dict(os.environ, {"MIDTRANS_SERVER_KEY": server_key}):
            with patch.object(main, "midtrans_request", return_value=verified_status) as request:
                notification = client.post(
                    "/payments/midtrans/notification",
                    json=payload,
                )
                self.assertEqual(notification.status_code, 200)
                self.assertEqual(notification.json()["status"], "paid")
                duplicate = client.post("/payments/midtrans/notification", json=payload)
                self.assertEqual(duplicate.status_code, 200)
                self.assertEqual(request.call_count, 1)

        account = client.get(
            "/auth/account",
            headers={"Authorization": f"Bearer {token}"},
        ).json()
        self.assertTrue(account["premium"])
        extended_until = datetime.fromisoformat(account["premium_until"])
        remaining = extended_until - datetime.now(timezone.utc)
        self.assertGreater(remaining, timedelta(days=29))
        self.assertLessEqual(remaining, timedelta(days=30))
        with main.db() as conn:
            payment = conn.execute(
                "SELECT status FROM payments WHERE order_id=?",
                (order_id,),
            ).fetchone()
        self.assertEqual(payment["status"], "paid")

    def test_midtrans_notification_rejects_invalid_signature(self):
        client, _, _, order_id = self.create_user_and_payment(
            "bad-signature@example.test"
        )
        with patch.dict(os.environ, {"MIDTRANS_SERVER_KEY": "SB-Mid-server-sandbox-test-key"}):
            with patch.object(main, "midtrans_request") as request:
                response = client.post(
                    "/payments/midtrans/notification",
                    json={
                        "order_id": order_id,
                        "status_code": "200",
                        "gross_amount": "49000.00",
                        "signature_key": "invalid",
                    },
                )
        self.assertEqual(response.status_code, 403)
        request.assert_not_called()

    def test_midtrans_capture_is_not_paid_until_fraud_status_is_accepted(self):
        client, token, user, order_id = self.create_user_and_payment(
            "pending-capture@example.test"
        )
        payload = {
            "order_id": order_id,
            "status_code": "200",
            "gross_amount": "49000.00",
        }
        server_key = "SB-Mid-server-sandbox-test-key"
        payload["signature_key"] = hashlib.sha512(
            f"{order_id}20049000.00{server_key}".encode("utf-8")
        ).hexdigest()

        with patch.dict(os.environ, {"MIDTRANS_SERVER_KEY": server_key}):
            with patch.object(main, "midtrans_request", return_value={
                "order_id": order_id,
                "currency": "IDR",
                "gross_amount": "49000.00",
                "transaction_status": "capture",
                "fraud_status": "challenge",
            }):
                response = client.post("/payments/midtrans/notification", json=payload)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "pending")
        account = client.get(
            "/auth/account",
            headers={"Authorization": f"Bearer {token}"},
        ).json()
        self.assertEqual(account["premium_until"], user["premium_until"])

    def test_models_can_be_loaded_from_external_persistent_directory(self):
        with tempfile.TemporaryDirectory() as model_root:
            group_dir = os.path.join(model_root, "Models", "authorized")
            model_dir = os.path.join(group_dir, "voice")
            os.makedirs(model_dir)
            with open(os.path.join(model_root, "folder_info.json"), "w", encoding="utf-8") as file:
                json.dump({"authorized": {"folder_path": "authorized"}}, file)
            with open(os.path.join(group_dir, "model_info.json"), "w", encoding="utf-8") as file:
                json.dump({
                    "voice": {
                        "enable": True,
                        "model_path": "voice.pth",
                        "owner": "Test Owner",
                        "consent_verified": True,
                    },
                }, file)
            with open(os.path.join(model_dir, "voice.pth"), "wb") as file:
                file.write(b"test model")

            with patch.object(main, "MODEL_ROOT", model_root):
                models = main.scan_models()

        self.assertEqual(len(models), 1)
        self.assertEqual(models[0]["id"], "authorized/voice")
        self.assertEqual(models[0]["problems"], [])

    def test_existing_database_gets_payment_order_id_migration(self):
        db_fd, legacy_db_path = tempfile.mkstemp(suffix=".db")
        os.close(db_fd)
        try:
            with closing(sqlite3.connect(legacy_db_path)) as conn:
                with conn:
                    conn.executescript("""
                    CREATE TABLE users (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL,
                        email TEXT NOT NULL UNIQUE,
                        password_hash TEXT NOT NULL,
                        premium_until TEXT,
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE sessions (
                        token TEXT PRIMARY KEY,
                        user_id INTEGER NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE payments (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER NOT NULL,
                        plan TEXT NOT NULL,
                        amount INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        provider TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    """)
            with patch.object(main, "DB_PATH", legacy_db_path):
                main.init_db()
            with closing(sqlite3.connect(legacy_db_path)) as conn:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(payments)")}
                indexes = {row[1] for row in conn.execute("PRAGMA index_list(payments)")}
            self.assertIn("order_id", columns)
            self.assertIn("idx_payments_order_id", indexes)
        finally:
            os.remove(legacy_db_path)


if __name__ == "__main__":
    unittest.main()
