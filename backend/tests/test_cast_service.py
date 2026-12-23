import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from app.api.services import cast_service
from app.schemas.cast import CastSearchParam


class TestCastService(unittest.TestCase):
    def test_unique_nonempty_strings(self):
        result = cast_service._unique_nonempty_strings(
            ["  Alice ", "alice", "", None, "BOB", "bob "]
        )
        self.assertEqual(result, ["Alice", "BOB"])

    def test_normalize_cast_image_url(self):
        self.assertEqual(
            cast_service._normalize_cast_image_url("//cdn.example.com/a.jpg"),
            "https://cdn.example.com/a.jpg",
        )
        self.assertIsNone(
            cast_service._normalize_cast_image_url("/api/v1/img-proxy/telegram/123.jpg")
        )
        self.assertIsNone(cast_service._normalize_cast_image_url("   "))
        self.assertEqual(
            cast_service._normalize_cast_image_url("https://img.example.com/1.jpg"),
            "https://img.example.com/1.jpg",
        )

    def test_build_cast_search_items_normalizes_and_fallbacks_photo_to_avatar(self):
        cast = SimpleNamespace(
            id=10,
            name="TestActor",
            cn_name="测试演员",
            avatar=None,
            photo="//cdn.example.com/photo.jpg",
            former_name=["OldName"],
        )
        items = cast_service._build_cast_search_items([(cast, None)])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["photo"], "https://cdn.example.com/photo.jpg")
        self.assertEqual(items[0]["avatar"], "https://cdn.example.com/photo.jpg")

    @patch("app.api.services.cast_service._load_cast_rows")
    @patch("app.api.services.cast_service._upsert_cast_from_network")
    @patch("app.api.services.cast_service.metatube")
    @patch("app.api.services.cast_service.av_base")
    @patch("app.api.services.cast_service._find_local_cast")
    def test_network_search_casts_falls_back_to_metatube_with_aliases(
        self,
        mock_find_local,
        mock_av_base,
        mock_metatube,
        mock_upsert,
        mock_load_rows,
    ):
        mock_find_local.return_value = SimpleNamespace(
            id=1,
            name="LocalName",
            cn_name="中文名",
            former_name=["旧艺名"],
        )
        mock_av_base.get_talent.return_value = None
        mock_metatube.is_configured.return_value = True
        mock_metatube.get_actor.return_value = (
            {
                "name": "LocalName",
                "avatar": "//cdn.example.com/mt_avatar.jpg",
                "former_name": ["AliasA"],
            },
            False,
        )
        mock_upsert.return_value = SimpleNamespace(id=1)
        mock_load_rows.return_value = [
            (
                SimpleNamespace(
                    id=1,
                    name="LocalName",
                    cn_name="中文名",
                    avatar="https://cdn.example.com/mt_avatar.jpg",
                    photo=None,
                    former_name=["旧艺名", "AliasA"],
                ),
                None,
            )
        ]

        res = cast_service.network_search_casts(
            CastSearchParam(keyword="中文名", page=1, page_size=20),
            db=MagicMock(),
        )
        self.assertEqual(res["code"], 0)
        self.assertTrue(res["data"]["found"])
        self.assertEqual(res["data"]["source"], "metatube")
        self.assertEqual(
            res["data"]["items"][0]["avatar"],
            "https://cdn.example.com/mt_avatar.jpg",
        )
        mock_metatube.get_actor.assert_called_once()
        _, kwargs = mock_metatube.get_actor.call_args
        self.assertIn("LocalName", kwargs["aliases"])
        self.assertIn("旧艺名", kwargs["aliases"])

    @patch("app.api.services.cast_service.acquire_cast_movie_write_lock")
    def test_upsert_cast_does_not_overwrite_existing_avatar_with_empty(self, mock_lock):
        existing = SimpleNamespace(
            id=5,
            name="Alice",
            former_name=["Alice"],
            avatar="https://cdn.example.com/keep.jpg",
        )
        db = MagicMock()
        db.query.return_value.filter.return_value.order_by.return_value.first.return_value = existing

        result = cast_service._upsert_cast_from_network(
            db, {"name": "Alice", "former_name": ["AliceNew"], "avatar": None}
        )
        self.assertEqual(result.avatar, "https://cdn.example.com/keep.jpg")
        self.assertIn("AliceNew", result.former_name)


if __name__ == "__main__":
    unittest.main()
