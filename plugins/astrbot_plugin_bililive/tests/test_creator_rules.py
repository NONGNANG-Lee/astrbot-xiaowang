"""Run this file directly from the plugin root. No web or live account needed."""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_bililive import creators as c, mentions, subscription as sub  # noqa: E402

A, B, X = "bot:GroupMessage:12", "bot:GroupMessage:13", "second:GroupMessage:12"


def flags(*on):
    return {key: key in on for key in mentions.BASE}


class CreatorRules(unittest.TestCase):
    def setUp(self):
        self.config = {
            "subscriptions": ["# note", f"101={A},{B}@all", f"102={A},{X}", "bad line"],
            "dynamic_subscriptions": [f"103={A}"],
        }
        self.live = sub.parse_subscriptions(self.config["subscriptions"])
        self.dyn = sub.parse_subscriptions(self.config["dynamic_subscriptions"])
        self.data = c.upgrade({A: {"notify_at_all_guard": True, "notify_at_all_renew": True}},
                              self.live, self.dyn)

    def test_migration_keeps_existing_pairs_only(self):
        self.assertEqual(set(self.data["rules"]), {"101", "102"})
        for uid in ("101", "102"):
            self.assertEqual(c.rule_for(self.data, uid, A)["mention"], {"guard": True, "renew": True})
        for uid, dest in (("103", A), ("102", X), ("101", B), ("104", A)):
            self.assertEqual(c.rule_for(self.data, uid, dest), {})

    def test_previous_single_switch_with_exceptions(self):
        for previous in (True, False):
            data = c.upgrade({A: {"notify_at_all": previous, "notify_at_all_end": not previous,
                                  "notify_at_all_dyn_draw": not previous}}, self.live, self.dyn)
            self.assertIs(c.mentions_all(c.rule_for(data, "101", A), "live", True), previous)
            self.assertIs(c.mentions_all(c.rule_for(data, "101", A), "end"), not previous)
            self.assertIs(c.mentions_all(c.rule_for(data, "103", A), "dyn_draw"), not previous)
            self.assertIs(c.mentions_all(c.rule_for(data, "103", A), "dyn_video", True), previous)

    def test_only_dynamic_switches_one_target(self):
        before = copy.deepcopy(self.config)
        req = dict(uid="101", umo=A, receive=flags("dyn"), mention=flags())
        edits = c.edits(self.config, self.data, self.live, self.dyn, req, "bot", 10)
        self.assertEqual(self.config, before)
        self.assertIn("# note", edits["subscriptions"])
        self.assertIn("bad line", edits["subscriptions"])
        live = sub.parse_subscriptions(edits["subscriptions"])
        dyn = sub.parse_subscriptions(edits["dynamic_subscriptions"])
        self.assertEqual(live["102"], self.live["102"])
        self.assertNotIn("101", sub.subscriptions_for_group(live, A))
        self.assertTrue(sub.group_at_all(live, "101", B))
        self.assertEqual(set(sub.subscriptions_for_group(dyn, A)), {"101", "103"})
        self.assertFalse(sub.group_at_all(dyn, "101", A))

    def test_only_start_suppresses_end_guard_and_renew(self):
        req = dict(uid="102", umo=A, receive=flags("live"), mention=flags("live"))
        edits = c.edits(self.config, self.data, self.live, self.dyn, req, "bot", 10)
        self.assertEqual(list(edits), [c.KEY])
        rule = c.rule_for(edits[c.KEY], "102", A)
        self.assertEqual([k for k in mentions.LABELS if c.receives(rule, k)], ["live"])
        self.assertEqual([k for k in mentions.LABELS if c.mentions_all(rule, k)], ["live"])
        self.assertTrue(c.mentions_all(c.rule_for(edits[c.KEY], "101", A), "guard"))

    def test_dynamic_subtypes_independent_of_live_and_comments(self):
        rule = dict(receive=dict(flags("dyn"), dyn_live=False), mention=dict(flags("dyn"), dyn_draw=False))
        self.assertTrue(c.receives(rule, "dyn_video"))
        self.assertFalse(c.receives(rule, "dyn_live"))
        self.assertFalse(c.receives(rule, "comment", True))
        self.assertTrue(c.mentions_all(rule, "dyn_live"))
        self.assertFalse(c.mentions_all(rule, "dyn_draw"))
        self.assertFalse(c.mentions_all(rule, "live"))

    def test_strict_payload_validation(self):
        req = dict(uid="101", umo=A, receive=flags("live"), mention=flags())
        self.assertEqual(c.validate(req, supports_guard=True), ("101", A))
        for change in (dict(uid="0"), dict(uid="10.1"), dict(umo="bot:FriendMessage:12"),
                       dict(umo=A + ",13"), dict(umo=A + "@all"), dict(receive={}),
                       dict(receive=flags("renew")), dict(mention=dict(flags(), guard=1)),
                       dict(mention=dict(flags(), unknown=True))):
            with self.assertRaises(ValueError):
                c.validate({**req, **change}, supports_guard=False)

    def test_quota_and_reconciliation(self):
        req = dict(uid="104", umo=A, receive=flags("dyn"), mention=flags())
        with self.assertRaises(ValueError):
            c.edits(self.config, self.data, self.live, self.dyn, req, "bot", 1)
        changed = copy.deepcopy(self.live)
        sub.remove_subscription(changed, "101", A)
        after = c.reconcile(self.data, self.live, changed, "subscriptions")
        self.assertNotIn("101", after["rules"])
        self.assertIn("102", after["rules"])
        self.assertIn("101", self.data["rules"])


if __name__ == "__main__":
    unittest.main()
