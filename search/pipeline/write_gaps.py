import os
"""Write gaps.json and GAPS.md for a consolidated generation from the audit's own receipts."""
import datetime, json, pathlib, sys
AUD = pathlib.Path(os.environ['TRASK_AUDIT_DIR'])
OUT = pathlib.Path(sys.argv[1])
def load(p): return json.loads((AUD / p).read_text())
steam = load('steam-resume/PROGRESS.json'); torc = load('catalog-pages/torcommunity/progress.json')
bounds = load('discord-audit/INTERIM-BOUNDS.json'); cov = load('catalog-pages/source-coverage.json')
sgc = load('steam-guide-comments/STATE.json'); patch = load('catalog-pages/swtor-patchnotes/progress.json')
forums = steam['threads']['by_forum']
steam_rows = {k: {'listed_in_sidebar': v['sidebar_threads'], 'discovered': v['discovered'], 'fetched': v['fetched']} for k, v in forums.items() if v['sidebar_threads']}
blocked = [r['url'] for r in cov['records'] if r['status'] == 'robots-blocked']
gaps = [
  {'id': 'discord-missing-servers', 'severity': 'high', 'what': 'Two registered Discord servers have no export at all.',
   'detail': bounds['missing_registered_targets'], 'evidence': 'discord-audit/INTERIM-BOUNDS.json'},
  {'id': 'discord-history-unproven', 'severity': 'high', 'what': 'Nothing proves the seven captured servers were exported back to their first message, or that every channel was exported.',
   'detail': {'all_history_proven': bounds['all_history_proven'], 'all_channels_proven': bounds['all_channels_proven'], 'exports_taken': '2026-05-24 to 2026-06-03; nothing newer'}, 'evidence': 'discord-audit/INTERIM-BOUNDS.json, discord-audit/target-summary.json'},
  {'id': 'steam-threads-undiscovered', 'severity': 'medium', 'what': 'Steam forum discovery stopped early; many threads the forum sidebar lists were never found.',
   'detail': {'by_forum': steam_rows, 'estimated_undiscovered_threads': steam['eta']['undiscovered_threads_estimate'], 'http_429_count': steam['http_429_count'], 'collector_last_update': steam['updated_at'], 'collector_alive': False}, 'evidence': 'steam-resume/PROGRESS.json'},
  {'id': 'steam-guide-comments', 'severity': 'medium', 'what': 'Comments on the 294 Steam guides were never collected (collector prepared, never started).',
   'detail': {'phase': sgc['phase'], 'started': sgc['started']}, 'evidence': 'steam-guide-comments/STATE.json'},
  {'id': 'torcommunity-partial', 'severity': 'low', 'what': 'TORCommunity (SWTOR conversation database) stopped part-way; the collector is no longer running.',
   'detail': {'expected': torc['expected_total'], 'collected': torc['collected'], 'remaining': torc['remaining'], 'failures': torc['failure_count'], 'aggregated_pages_in_this_generation': 8142}, 'evidence': 'catalog-pages/torcommunity/progress.json, aggregation-receipt.json'},
  {'id': 'catalog-collected-after-aggregation', 'severity': 'low', 'what': 'A few catalog pages written after the last aggregation (2026-10-16 01:04 UTC) are not in supplementary-web.sqlite and so not in this generation.',
   'detail': 'torcommunity manifest has 8,232 rows vs 8,142 aggregated pages', 'evidence': 'catalog-pages/torcommunity/manifest.jsonl, aggregation-receipt.json'},
  {'id': 'wiki-selected-scope', 'severity': 'low', 'what': 'Wookieepedia and PCGamingWiki cover a selected KotOR-related set of pages, not the whole wikis.',
   'detail': 'Wookieepedia 5,920 baseline + 578 supplement pages from a local XML dump; PCGamingWiki 4 + 14 pages', 'evidence': 'COVERAGE.md'},
  {'id': 'robots-blocked', 'severity': 'low', 'what': 'Pages blocked by robots.txt were not collected.', 'detail': blocked + ['https://kotor.neocities.org (site opts out)'], 'evidence': 'catalog-pages/source-coverage.json'},
  {'id': 'mybook-raw-lost', 'severity': 'medium', 'what': 'The MyBook drive is gone: raw HTML captures, the full corpus.sqlite (with its FTS index) and the community-bots repo are unreachable.',
   'detail': 'The page text survives in the frozen source.sqlite snapshot (sha 03f43fc9...), so this generation loses no page text, but raw captures cannot be re-parsed and the original Discord ZIPs only survive as the restored copies.', 'evidence': 'gen-20261014T-captured-web/generation.json'},
  {'id': 'github-excluded', 'severity': 'info', 'what': 'GitHub is excluded on purpose (user decision 2026-10-14).', 'detail': None, 'evidence': 'github-removal-receipt.json'},
  {'id': 'lucasforums-reconstruction', 'severity': 'info', 'what': 'LucasForums comes from the archive reconstruction; it matches every listed thread but cannot prove every historical post survived.', 'detail': None, 'evidence': 'COVERAGE.md'},
]
resolved = [{'id': 'swtor-patchnotes', 'what': 'SWTOR patch notes: all 373 linked records collected (an earlier note said ~268 were missing; the collector receipt says finished with no gap).',
             'detail': {k: patch[k] for k in ('discovered', 'collected', 'remaining', 'finished')}, 'evidence': 'catalog-pages/swtor-patchnotes/progress.json'}]
doc = {'generation': OUT.name, 'written_at': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'full_community_coverage': False, 'gaps': gaps, 'checked_and_closed': resolved, 'audit_root': str(AUD)}
(OUT / 'gaps.json').write_text(json.dumps(doc, indent=2))
md = [f'# Known gaps in {OUT.name}', '', 'This collection is built from what survived. It is not a complete record of the KotOR community. Each gap below points to the receipt it comes from (paths are relative to ' + str(AUD) + ').', '']
for g in gaps:
    md.append(f"- **{g['id']}** ({g['severity']}): {g['what']} Evidence: `{g['evidence']}`.")
md += ['', 'Checked and closed:', ''] + [f"- **{r['id']}**: {r['what']}" for r in resolved]
(OUT / 'GAPS.md').write_text('\n'.join(md) + '\n')
print('wrote', len(gaps), 'gaps')
