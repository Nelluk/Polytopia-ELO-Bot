"""Tests for the $tp / $tribepoints command including '$tp all'."""

from types import SimpleNamespace
import unittest
from unittest import mock

from tests.test_newgame_worker import import_offline_runtime

misc = import_offline_runtime('modules.misc')


class _FakeChannel:
    def __init__(self, messages):
        self._messages = messages
        self.fetched = []

    async def fetch_message(self, message_id):
        self.fetched.append(message_id)
        return SimpleNamespace(content=self._messages[message_id])


class _FakeCtx:
    def __init__(self):
        self.prefix = '$'
        self.invoked_with = 'tp'
        self.sent = []
        self.allowed_mentions = []

    async def send(self, content, allowed_mentions=None):
        self.sent.append(content)
        self.allowed_mentions.append(allowed_mentions)


class TribepointsTests(unittest.IsolatedAsyncioTestCase):
    def _make_cog(self, messages):
        channel = _FakeChannel(messages)
        guild = SimpleNamespace(get_channel=lambda _cid: channel)
        bot = SimpleNamespace(get_guild=lambda _gid: guild)
        cog = misc.misc.__new__(misc.misc)
        cog.bot = bot
        return cog, channel

    async def test_tp_all_sends_both_2v2_and_3v3_messages(self):
        messages = {
            1326600885937377444: 'Archi 2v2\n<emoji>',
            1326600895525290134: 'Archi 3v3\n<emoji>',
        }
        cog, channel = self._make_cog(messages)
        ctx = _FakeCtx()

        with mock.patch.dict(misc.settings.server_ids, {'polychampions': 1}):
            await cog.tribepoints.callback(cog, ctx, 'all')

        self.assertEqual(channel.fetched, [1326600885937377444, 1326600895525290134])
        self.assertEqual(
            [m.strip() for m in ctx.sent],
            ['Archi 2v2\n<emoji>', 'Archi 3v3\n<emoji>'],
        )
        for mention_policy in ctx.allowed_mentions:
            self.assertIsNotNone(mention_policy)

    async def test_tp_all_with_specific_mode_in_either_order(self):
        messages = {
            1326600885937377444: 'Dry 2v2\n<emoji>',
            1326600895525290134: 'Dry 3v3\n<emoji>',
        }
        cog, _ = self._make_cog(messages)

        for args in (('all', '2v2'), ('2v2', 'all')):
            ctx = _FakeCtx()
            with mock.patch.dict(misc.settings.server_ids, {'polychampions': 1}):
                await cog.tribepoints.callback(cog, ctx, *args)
            self.assertEqual([m.strip() for m in ctx.sent], ['Dry 2v2\n<emoji>'])
            self.assertEqual(len(ctx.allowed_mentions), 1)
            self.assertIsNotNone(ctx.allowed_mentions[0])

    async def test_tp_all_splits_long_messages_and_disables_mentions(self):
        long_lines = [f'Map {i} 2v2 <:tribe:{100000 + i}>' for i in range(120)]
        long_content = '\n'.join(long_lines)
        self.assertGreater(len(long_content), 2000)
        messages = {
            1326600885937377444: long_content,
        }
        cog, _ = self._make_cog(messages)
        ctx = _FakeCtx()

        with mock.patch.dict(misc.settings.server_ids, {'polychampions': 1}):
            await cog.tribepoints.callback(cog, ctx, 'all', '2v2')

        self.assertGreater(len(ctx.sent), 1)
        self.assertTrue(all(len(chunk) <= 2000 for chunk in ctx.sent))
        self.assertEqual('\n'.join(chunk.strip() for chunk in ctx.sent), long_content)
        self.assertTrue(all(m is not None for m in ctx.allowed_mentions))

    async def test_tp_all_rejects_invalid_mode(self):
        cog, channel = self._make_cog({})
        ctx = _FakeCtx()

        with mock.patch.dict(misc.settings.server_ids, {'polychampions': 1}):
            await cog.tribepoints.callback(cog, ctx, 'all', '4v4')

        self.assertEqual(channel.fetched, [])
        self.assertEqual(ctx.sent, ['Invalid mode passed. *Example:* `$tp all 2v2`'])

    async def test_tp_existing_map_mode_still_filters(self):
        messages = {
            1326600885937377444: 'Archi 2v2\n<emoji1>\n\nDry 2v2\n<emoji2>\n',
        }
        cog, _ = self._make_cog(messages)
        ctx = _FakeCtx()

        with (
            mock.patch.dict(misc.settings.server_ids, {'polychampions': 1}),
            mock.patch.object(misc.utilities, 'get_map_type', side_effect=lambda s: 'Archipelago' if s == 'archi' else None),
        ):
            await cog.tribepoints.callback(cog, ctx, 'archi', '2v2')

        self.assertEqual(ctx.sent, ['Archi 2v2 Tribe Points:\n<emoji1>\n'])
