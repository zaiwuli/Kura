"""API Token 与 JWT 双模鉴权单元测试。"""

import unittest

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import api_key_or_jwt, get_current_user, verify_api_key
from app.core.database import Base, get_db
from app.core.security import create_access_token
from app.models.token import Token
from app.models.user import User


def _build_test_app(session_factory):
    app = FastAPI()

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    @app.get("/api/v1/config/test")
    def config_test(user: User = Depends(get_current_user)):
        return {"username": user.username}

    @app.get("/api/v1/share/api-key")
    def share_api_key(token: Token = Depends(verify_api_key)):
        return {"token_key": token.token_key}

    @app.get("/api/v1/share/either")
    def share_either(identity=Depends(api_key_or_jwt)):
        if isinstance(identity, Token):
            return {"kind": "token", "token_key": identity.token_key}
        return {"kind": "user", "username": identity.username}

    return app


class TestApiTokenAuth(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(
            bind=self.engine,
            tables=[User.__table__, Token.__table__],
        )
        self.Session = sessionmaker(bind=self.engine)
        self.db = self.Session()

        self.user = User(id=1, username="admin", hashed_password="hashed-password")
        self.api_token = Token(id=1, token_key="ai-bot", token_value="kura-test-token-001")
        self.db.add(self.user)
        self.db.add(self.api_token)
        self.db.commit()

        self.jwt_token = create_access_token({"sub": "admin"})
        self.app = _build_test_app(self.Session)
        self.client = TestClient(self.app)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_x_api_key_valid_passes_get_current_user(self):
        resp = self.client.get(
            "/api/v1/config/test",
            headers={"X-API-Key": "kura-test-token-001"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"username": "admin"})

    def test_bearer_api_token_valid_passes_get_current_user(self):
        resp = self.client.get(
            "/api/v1/config/test",
            headers={"Authorization": "Bearer kura-test-token-001"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"username": "admin"})

    def test_bearer_jwt_remains_compatible(self):
        resp = self.client.get(
            "/api/v1/config/test",
            headers={"Authorization": f"Bearer {self.jwt_token}"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"username": "admin"})

    def test_invalid_and_missing_credentials_return_401(self):
        # 缺失认证头
        self.assertEqual(self.client.get("/api/v1/config/test").status_code, 401)
        # 错误 X-API-Key
        self.assertEqual(
            self.client.get("/api/v1/config/test", headers={"X-API-Key": "bad-key"}).status_code,
            401,
        )
        # 错误 Bearer
        self.assertEqual(
            self.client.get(
                "/api/v1/config/test",
                headers={"Authorization": "Bearer bad-token"},
            ).status_code,
            401,
        )
        # 删除后的 Token
        self.db.delete(self.api_token)
        self.db.commit()
        self.assertEqual(
            self.client.get(
                "/api/v1/config/test",
                headers={"X-API-Key": "kura-test-token-001"},
            ).status_code,
            401,
        )
        self.assertEqual(
            self.client.get(
                "/api/v1/config/test",
                headers={"Authorization": "Bearer kura-test-token-001"},
            ).status_code,
            401,
        )

    def test_fallback_user_when_no_user_exists(self):
        self.db.delete(self.user)
        self.db.commit()
        resp = self.client.get(
            "/api/v1/config/test",
            headers={"X-API-Key": "kura-test-token-001"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"username": "api-token:ai-bot"})

    def test_verify_api_key_and_api_key_or_jwt(self):
        # verify_api_key 支持 X-API-Key 与 Bearer <api_token>
        r1 = self.client.get("/api/v1/share/api-key", headers={"X-API-Key": "kura-test-token-001"})
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json(), {"token_key": "ai-bot"})

        r2 = self.client.get(
            "/api/v1/share/api-key",
            headers={"Authorization": "Bearer kura-test-token-001"},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json(), {"token_key": "ai-bot"})

        # api_key_or_jwt 支持 X-API-Key、Bearer API Token 与 JWT
        r3 = self.client.get("/api/v1/share/either", headers={"X-API-Key": "kura-test-token-001"})
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json(), {"kind": "token", "token_key": "ai-bot"})

        r4 = self.client.get(
            "/api/v1/share/either",
            headers={"Authorization": f"Bearer {self.jwt_token}"},
        )
        self.assertEqual(r4.status_code, 200)
        self.assertEqual(r4.json(), {"kind": "user", "username": "admin"})


if __name__ == "__main__":
    unittest.main()
