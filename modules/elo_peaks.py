"""Rebuild peaks from surviving snapshots, including formerly eligible guilds."""

from __future__ import annotations


def peak_candidates(*, global_scope, param, target_count=None):
    """Return SQL shared by targeted reversals and the read-only audit.

    The first two parameters are bot Discord IDs. Bot ratings have a separate
    zero baseline and never receive game deltas. Exclude them entirely.
    """
    if global_scope:
        source = 'discordmember d'
        target = 'd'
        owner = 'p.discord_member_id'
        suffix = '_global'
    else:
        source = 'player p JOIN discordmember d ON d.id = p.discord_member_id'
        target = 'p'
        owner = 'p.id'
        suffix = ''
    scope = ''
    if target_count is not None:
        if target_count < 1:
            raise ValueError('An empty target list is not a full audit')
        scope = f"AND {target}.id IN ({', '.join([param] * target_count)})"

    return f"""
        WITH targets AS (
            SELECT {target}.id, {target}.elo_max, {target}.elo_max_moonrise,
                   {target}.elo_max_alltime, {target}.elo, {target}.elo_moonrise,
                   {target}.elo_alltime
            FROM {source}
            WHERE d.discord_id NOT IN ({param}, {param}) {scope}
        ), history AS (
            SELECT {owner} AS id,
                   MAX(l.elo_after_game{suffix}) AS air,
                   MAX(l.elo_after_game{suffix}_moonrise) AS moonrise,
                   MAX(l.elo_after_game{suffix}_alltime) AS alltime
            FROM targets t
            JOIN player p ON {owner} = t.id
            JOIN lineup l ON l.player_id = p.id
            JOIN game g ON g.id = l.game_id
            WHERE g.is_completed AND g.is_confirmed AND g.is_ranked
              AND g.winner_id IS NOT NULL AND g.completed_ts IS NOT NULL
            GROUP BY {owner}
        ), peaks AS (
            SELECT t.*,
                   CASE WHEN h.air > 1000 THEN h.air ELSE 1000 END AS new_air,
                   CASE WHEN h.moonrise > 1000 THEN h.moonrise ELSE 1000 END AS new_moonrise,
                   CASE WHEN h.alltime > 1000 THEN h.alltime ELSE 1000 END AS new_alltime
            FROM targets t LEFT JOIN history h ON h.id = t.id
        )
    """


def restore_peaks(db, bot_ids, player_ids, member_ids):
    """Run inside the caller's ELO transaction, once per reversal batch."""
    for global_scope, table, ids in (
        (False, 'player', player_ids),
        (True, 'discordmember', member_ids),
    ):
        ordered = sorted(ids)
        for start in range(0, len(ordered), 500):
            batch = ordered[start:start + 500]
            sql = peak_candidates(
                global_scope=global_scope, param=db.param, target_count=len(batch)
            )
            db.execute_sql(sql + f"""
                UPDATE {table} AS r
                SET elo_max = h.new_air, elo_max_moonrise = h.new_moonrise,
                    elo_max_alltime = h.new_alltime
                FROM peaks h
                WHERE r.id = h.id AND (
                    r.elo_max <> h.new_air OR r.elo_max_moonrise <> h.new_moonrise
                    OR r.elo_max_alltime <> h.new_alltime
                )
            """, (*bot_ids, *batch))


def preview_sql(*, global_scope):
    """Aggregate changes only. Never return identities or individual ratings."""
    return peak_candidates(global_scope=global_scope, param='%s') + """
        SELECT era, COUNT(DISTINCT id) AS profiles, COUNT(*) AS fields,
               COUNT(*) FILTER (WHERE reduction < 0) AS increases,
               MAX(reduction) AS largest_drop,
               COUNT(*) FILTER (WHERE reduction >= 25) AS drops_25_plus,
               COUNT(*) FILTER (WHERE proposed = 1000) AS to_baseline,
               COUNT(*) FILTER (WHERE proposed < rating) AS below_current
        FROM peaks CROSS JOIN LATERAL (VALUES
            ('air', elo_max - new_air, new_air, elo),
            ('moonrise', elo_max_moonrise - new_moonrise, new_moonrise, elo_moonrise),
            ('alltime', elo_max_alltime - new_alltime, new_alltime, elo_alltime)
        ) changes(era, reduction, proposed, rating)
        WHERE reduction <> 0
        GROUP BY GROUPING SETS ((era), ())
        ORDER BY era
    """
