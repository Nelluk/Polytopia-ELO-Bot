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

    async def send(self, content):
        self.sent.append(content)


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
        self.assertEqual(ctx.sent, ['Archi 2v2\n<emoji>', 'Archi 3v3\n<emoji>'])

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
            self.assertEqual(ctx.sent, ['Dry 2v2\n<emoji>'])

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
