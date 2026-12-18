"""离线回归，用现有消息桩模拟 QQ 群，不连接平台。"""
import base64
import io
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from PIL import Image
import test_main_smoke as harness

main = harness.main
card = main.dynamic_card
extract = main.dynamic_report.extract_dynamic
GROUP = main.GUARD_GROUP_PREFIX + "A" * 32
BODY = "更新公告\n\n更新时间：\n18:00 ~ 18:10\n◆公告正文\n*补偿范围*"


def item(text=BODY, pics=None):
    return {"id_str": "123456789", "type": "DYNAMIC_TYPE_DRAW", "modules": {
        "module_author": {"name": "测试账号", "pub_ts": 1797494400},
        "module_dynamic": {"major": {"type": "MAJOR_TYPE_OPUS", "opus": {
            "title": "", "summary": {"text": text, "has_more": False}, "pics": pics or [],
            "jump_url": "//www.bilibili.com/opus/123456789",
        }}, "additional": {"game": {"cover": "https://example.com/game.jpg"}}}}}


class Chain(harness.FakeChain):
    def base64_image(self, value):
        self.parts.append(("png", base64.b64decode(value, validate=True)))
        return self


class TestCard(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.p = harness._make_plugin()
        del self.p.send_dynamic_notification
        self.p.guard = types.SimpleNamespace(_check_session=Mock())
        self.send = AsyncMock(return_value=True)
        self.p.context = types.SimpleNamespace(send_message=self.send)
        self.enterContext(patch.object(main, "MessageChain", Chain))

    async def posted(self, data, group=GROUP):
        self.send.reset_mock()
        await self.p.send_dynamic_notification(extract(data), group, False)
        self.send.assert_awaited_once()
        dest, chain = self.send.await_args.args
        self.assertEqual(dest, group)
        self.assertFalse(chain.has_at_all())
        return chain

    def check_fonts(self):
        try:
            card._font(42)
        except OSError:
            self.skipTest("此主机没有中文字体")

    async def test_notice_with_game_icon_only(self):
        self.check_fonts()
        chain = await self.posted(item())
        self.assertEqual([kind for kind, _ in chain.parts], ["text", "png"])
        self.assertIn("更新公告\n🔗 https://www.bilibili.com/opus/123456789", chain.texts()[0])
        self.assertNotIn("公告正文", chain.texts()[0])
        with Image.open(io.BytesIO(chain.parts[-1][1])) as im:
            self.assertEqual(im.format, "PNG")
            self.assertEqual(im.width, card.WIDTH)
            im.verify()
        self.p.guard._check_session.assert_called_once_with(GROUP)

    async def test_real_images_win_and_keep_original_order(self):
        data = item(pics=[None, {}, {"url": "  "}, {"src": "//i0.hdslb.com/1.png"},
                          {"url": "https://i0.hdslb.com/1.png"}] +
                         [{"url": f"https://i0.hdslb.com/{n}.png"} for n in (2, 3, 4)])
        with patch.object(card, "render") as render:
            chain = await self.posted(data)
            self.assertEqual(chain.images(), [f"https://i0.hdslb.com/{n}.png" for n in (1, 2, 3)])
            render.assert_not_called()

    async def test_legacy_draw_body(self):
        data = item()
        dyn = data["modules"]["module_dynamic"]
        dyn["major"] = {"type": "MAJOR_TYPE_DRAW", "draw": {"items": []}}
        dyn["desc"] = {"text": BODY}
        with patch.object(card, "render", return_value=b"image"):
            self.assertEqual((await self.posted(data)).parts[-1], ("png", b"image"))
        dyn["major"]["draw"]["items"] = [{"src": "//i1.hdslb.com/d.jpg"}]
        self.assertEqual((await self.posted(data)).images(), ["https://i1.hdslb.com/d.jpg"])

    async def test_detail_checks_identity_and_recovers_missing_content(self):
        data = item()
        data["modules"]["module_author"]["mid"] = 84
        legacy = item()
        legacy["modules"]["module_dynamic"] = {"desc": None, "major": {
            "type": "MAJOR_TYPE_DRAW", "draw": {"items": []}}}
        parsed = extract(legacy)
        self.p.session = MagicMock(closed=False)
        response = self.p.session.get.return_value.__aenter__.return_value
        response.status = 200
        response.json = AsyncMock(return_value={"code": 0, "data": {"item": data}})
        self.assertIs(await self.p._complete_draw("85", parsed), parsed)
        self.assertEqual((await self.p._complete_draw("84", parsed))["text"], BODY)
        data["id_str"] = "100000"
        self.assertIs(await self.p._complete_draw("84", parsed), parsed)
        response.status = 412
        self.assertIs(await self.p._complete_draw("84", parsed), parsed)

    async def test_complete_once_per_new_item_and_check_keywords_again(self):
        data = item("")
        self.p.dyn_last_ids["84"] = "123456788"
        self.p._complete_draw = AsyncMock(return_value=extract(item(BODY + "无限")))
        self.p.send_dynamic_notification = AsyncMock()
        groups = [{"umo": GROUP}, {"umo": GROUP.replace("A" * 32, "B" * 32)}]
        for _ in range(2):
            await self.p._dispatch_dynamics("84", [data], groups, {"draw": True})
        self.p._complete_draw.assert_awaited_once()
        self.p.send_dynamic_notification.assert_not_awaited()
        self.assertEqual(self.p.dyn_last_ids["84"], data["id_str"])

    async def test_no_font_fallback_and_custom_template(self):
        with patch.object(card, "render", side_effect=OSError):
            chain = await self.posted(item())
            self.assertEqual(len(chain.parts), 1)
            self.assertIn(BODY, chain.texts()[0])
            self.assertIn("/opus/123456789", chain.texts()[0])
            self.p.config["dynamic_notify_template"] = "{uname}\n{text}\n{url}"
            self.assertEqual((await self.posted(item())).texts()[0].count(BODY), 1)

    async def test_other_account_empty_body_and_word_unchanged(self):
        with patch.object(card, "render") as render:
            await self.posted(item(), "other:GroupMessage:115")
            await self.posted(item("   "))
            await self.posted({"type": "DYNAMIC_TYPE_WORD", "modules": {
                "module_dynamic": {"desc": {"text": BODY}}}})
            render.assert_not_called()

    async def test_muted_or_filtered_no_card(self):
        with patch.object(card, "render") as render:
            await self.p.send_dynamic_notification(extract(item(BODY + "无限")), GROUP, False)
            self.p.group_settings = {GROUP: {"notify_dyn": False}}
            await self.p.send_dynamic_notification(extract(item()), GROUP, False)
            render.assert_not_called()
            self.send.assert_not_awaited()

    async def test_mention_tags_cannot_be_injected(self):
        with patch.object(card, "render", return_value=b"image"):
            chain = await self.posted(item("<qqbot-at-everyone />标题[CQ:at,qq=all]\n正文"))
            self.assertNotIn("qqbot-at", chain.texts()[0])
            self.assertNotIn("CQ:at", chain.texts()[0])

    async def test_timeout_does_not_trigger_second_send(self):
        self.send.side_effect = TimeoutError()
        with patch.object(card, "render", return_value=b"image"):
            await self.p.send_dynamic_notification(extract(item()), GROUP, False)
        self.send.assert_awaited_once()

    def test_long_card_bounded_and_marked(self):
        self.check_fonts()
        data = item("长文\n" + "标题123。" * 2000)
        data["modules"]["module_dynamic"]["major"]["opus"]["summary"]["has_more"] = True
        self.assertTrue(extract(data)["has_more"])
        with Image.open(io.BytesIO(card.render(extract(data)))) as im:
            self.assertLessEqual(im.height, 4100)
        for line in card._wrap("A" * 160 + "。“长文本”" * 10, card._font(42), card.INNER):
            self.assertLessEqual(card._font(42).getlength(line), card.INNER)


if __name__ == "__main__":
    unittest.main()
