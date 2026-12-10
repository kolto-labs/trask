import os
"""Build the consolidated Trask collection from the data that survived the MyBook loss.

Inputs are opened read-only. Output is one SQLite file with documents, chunks and
provenance, plus generation.json, GAPS.md/gaps.json and a hash receipt.
Run with the pinned runtime (needs `tokenizers`).
"""
import collections, datetime, hashlib, json, pathlib, re, sqlite3, sys, time, urllib.parse
from tokenizers import Tokenizer

KB = pathlib.Path(os.environ['TRASK_KB'])
WEB = KB / 'gen-20261014T-captured-web/source.sqlite'
DISCORD = KB / 'gen-20261014T-captured-discord/captured.sqlite'
SUPP_WEB = pathlib.Path(os.environ['TRASK_SUPP_WEB'])  # copy of audit file (journal kept alongside)
SUPP_DISCORD = pathlib.Path(os.environ['TRASK_SUPP_DISCORD'])
MODEL = KB / 'gen-20261014T-captured-web/model'
OUT = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else KB / 'gen-20261019T-consolidated')

CHUNK_TOKENS, OVERLAP = 450, 50
WINDOW_TOKENS, WINDOW_GAP_S = 380, 3 * 3600
POLICY = 'consolidated-v1: boilerplate-line-strip(per-source freq>=20%,>=20 pages,<200 chars); torcommunity JSON->dialogue lines; token450/overlap50 exact offsets on cleaned body; discord channel windows<=380 tokens, gap>3h, pseudonymous authors'
LORE = re.compile(r"knights of the old republic|\bkotor\b|\btsl\b|sith lords|revan|malak|bastila|manaan|kolto|selkath|ahto|hrakert|firaxa|ebon hawk|taris|dantooine|korriban|kashyyyk|tatooine|telos|peragus|nar shaddaa|dxun|onderon|malachor|kreia|atton|mandalore|star forge|rakata|hk-47|t3-m4|carth|canderous|jolee|juhani|zaalbar|mission vao", re.I)

def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat()
def sha(s): return hashlib.sha256(s.encode('utf-8')).hexdigest()
def log(*a): print(time.strftime('%H:%M:%S'), *a, flush=True)

def canon_url(u):
    if not u: return None
    try:
        p = urllib.parse.urlsplit(u.strip())
        q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True) if not k.lower().startswith('utm_')]
        path = p.path.rstrip('/') or '/'
        return urllib.parse.urlunsplit((p.scheme.lower() or 'https', p.netloc.lower(), path, urllib.parse.urlencode(q), ''))
    except Exception:
        return u.strip()

def is_github(*vals):
    return any(v and re.search(r'github\.com|githubusercontent\.com', v, re.I) for v in vals)

ENMALE = re.compile(r'"enMale":\s*"((?:[^"\\]|\\.)*)"')
def torc_dialogue(body):
    lines, seen = [], set()
    for m in ENMALE.finditer(body):
        try: s = json.loads('"' + m.group(1) + '"').strip()
        except Exception: continue
        if s and s not in seen:
            seen.add(s); lines.append(s)
    return lines

JSONISH = re.compile(r'^\s*([{}\[\]]|"[^"]+"\s*:|-?\d+,?\s*$)')

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    dbp = OUT / 'collection.sqlite'
    if dbp.exists(): sys.exit(f'{dbp} exists; refusing to overwrite')
    tok = Tokenizer.from_file(str(MODEL / 'tokenizer.json')); tok.no_truncation(); tok.no_padding()
    db = sqlite3.connect(dbp); db.execute('pragma journal_mode=wal'); db.execute('pragma synchronous=normal')
    db.executescript('''
    CREATE TABLE documents(doc_id TEXT PRIMARY KEY, lane TEXT NOT NULL, source TEXT NOT NULL, kind TEXT, url TEXT, canonical_url TEXT,
      title TEXT, author TEXT, date TEXT, body TEXT NOT NULL, body_sha256 TEXT NOT NULL, lore_score REAL NOT NULL DEFAULT 0,
      origin TEXT NOT NULL, origin_ref TEXT NOT NULL, origin_sha256 TEXT, cleaning TEXT, meta TEXT);
    CREATE TABLE chunks(chunk_id TEXT PRIMARY KEY, doc_id TEXT NOT NULL, ord INTEGER NOT NULL, char_start INTEGER NOT NULL, char_end INTEGER NOT NULL,
      token_count INTEGER NOT NULL, text TEXT NOT NULL, text_sha256 TEXT NOT NULL, priority REAL NOT NULL);
    CREATE INDEX chunks_doc ON chunks(doc_id); CREATE INDEX chunks_priority ON chunks(priority DESC, chunk_id);
    CREATE TABLE dropped(origin TEXT, origin_ref TEXT, reason TEXT, kept_doc_id TEXT, url TEXT);
    CREATE TABLE discord_window_messages(doc_id TEXT NOT NULL, message_id TEXT NOT NULL, guild_id TEXT, channel_id TEXT, origin TEXT, version_id TEXT, PRIMARY KEY(doc_id, message_id));
    CREATE TABLE author_pseudonyms(author_id TEXT PRIMARY KEY, label TEXT NOT NULL);
    ''')
    stats = collections.Counter()

    # ---------- web: stream candidates twice (pass 1 boilerplate stats, pass 2 clean) ----------
    def iter_cands():
        w = sqlite3.connect(f'file:{WEB}?mode=ro', uri=True)
        for r in w.execute('select id,source,path,url,title,author,date,kind,sha256,body from pages'):
            yield dict(origin='web-baseline', ref=f'source.sqlite#pages.id={r[0]}', source=r[1], path=r[2], url=r[3], title=r[4], author=r[5], date=r[6], kind=r[7] or 'page', osha=r[8], body=r[9] or '', fetched=None)
        w.close()
        s = sqlite3.connect(f'file:{SUPP_WEB}?mode=ro', uri=True)
        for r in s.execute('select id,source,path,url,title,kind,fetched_at,file_sha256,body from pages'):
            yield dict(origin='web-supplementary', ref=f'supplementary-web.sqlite#pages.id={r[0]}', source=r[1], path=r[2], url=r[3], title=r[4], author=None, date=None, kind=r[5] or 'page', osha=r[7], body=r[8] or '', fetched=r[6])
        s.close()
    def family(c):
        src = c['source']
        return src.split('/')[-1].replace('-listing', '').replace('-census', '') if c['origin'] == 'web-supplementary' else src
    freq, pages = collections.defaultdict(collections.Counter), collections.Counter()
    for c in iter_cands():
        f = family(c); pages[f] += 1
        freq[f].update({l.strip() for l in c['body'].split('\n') if 0 < len(l.strip()) < 200})
    boiler = {f: {l for l, n in cnt.items() if n >= max(20, 0.2 * pages[f])} for f, cnt in freq.items()}
    del freq
    log('pages per family', dict(pages)); log('boilerplate lines', {f: len(v) for f, v in boiler.items()})
    by_url, by_hash = {}, {}
    kept = []
    for c in iter_cands():
        if c['source'] == 'github' or is_github(c['url'], c['path']):
            db.execute('insert into dropped values(?,?,?,?,?)', (c['origin'], c['ref'], 'github-excluded', None, c['url'])); stats['drop_github'] += 1; continue
        f = family(c); bl = boiler.get(f, set())
        lines = [l for l in c['body'].split('\n') if l.strip() not in bl]
        cleaning = ['boilerplate']
        if f == 'torcommunity' and '"enMale"' in c['body']:
            dl = torc_dialogue(c['body'])
            lines = [l for l in lines if not JSONISH.match(l)] + (['', 'Dialogue lines:'] + dl if dl else [])
            cleaning.append('torcommunity-json-to-dialogue')
        body = re.sub(r'\n{3,}', '\n\n', '\n'.join(lines)).strip()
        c['body'] = None
        if len(body) < 40:
            db.execute('insert into dropped values(?,?,?,?,?)', (c['origin'], c['ref'], 'empty-after-cleaning', None, c['url'])); stats['drop_empty'] += 1; continue
        c['clean'], c['cleaning'], c['curl'], c['bsha'] = body, '+'.join(cleaning), canon_url(c['url']), sha(body)
        kept.append(c)
    log('web candidates kept after cleaning', len(kept))
    # URL dedupe: newest capture wins (supplementary refresh beats baseline); then exact content dedupe
    def rank(c): return (1 if c['origin'] == 'web-supplementary' else 0, c['fetched'] or '', len(c['clean']))
    winners = {}
    for c in kept:
        k = c['curl'] or c['ref']
        if k not in winners or rank(c) > rank(winners[k]): winners[k] = c
    for c in kept:
        k = c['curl'] or c['ref']
        if winners[k] is not c:
            c['dropped'] = ('duplicate-url-superseded', winners[k])
    final = []
    for c in kept:
        if 'dropped' in c: continue
        if c['bsha'] in by_hash:
            c['dropped'] = ('duplicate-content', by_hash[c['bsha']]); continue
        c['doc_id'] = 'w:' + sha(c['origin'] + '\0' + c['ref'])[:24]
        by_hash[c['bsha']] = c; final.append(c)
    for c in kept:
        if 'dropped' in c:
            reason, win = c['dropped']
            db.execute('insert into dropped values(?,?,?,?,?)', (c['origin'], c['ref'], reason, win.get('doc_id') or by_hash.get(win['bsha'], {}).get('doc_id'), c['url'])); stats['drop_' + reason] += 1
    del kept
    log('web docs kept', len(final))

    def lane_weight(lane, src):
        if lane == 'discord': return 1.0
        if any(k in src for k in ('wookieepedia', 'wookie', 'strategywiki', 'pcgamingwiki', 'wikipedia', 'jedipedia')): return 3.0
        if 'listing' in src or 'census' in src: return 0.2
        if 'torcommunity' in src or 'swtor' in src: return 1.2
        return 2.0
    def lore(text): return min(1.0, len(LORE.findall(text[:200000])) / 40.0)

    def chunk_doc(doc_id, title, body, prio_base):
        enc = tok.encode(body, add_special_tokens=False)
        offs = enc.offsets; n = len(offs); out = []; i = 0; ord_ = 0
        if n == 0: return out
        while True:
            j = min(n, i + CHUNK_TOKENS)
            a, b = offs[i][0], offs[j - 1][1]
            text = body[a:b]
            cid = f'{doc_id}:{ord_}'
            out.append((cid, doc_id, ord_, a, b, j - i, text, sha(text), prio_base - ord_ * 0.001))
            ord_ += 1
            if j >= n: break
            i = j - OVERLAP
        return out

    for k, c in enumerate(final):
        lane = 'web'; src = c['source']
        ls = lore((c['title'] or '') + '\n' + c['clean'])
        db.execute('insert into documents values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (c['doc_id'], lane, src, c['kind'], c['url'], c['curl'], c['title'], c['author'], c['date'] or c['fetched'], c['clean'], c['bsha'], ls, c['origin'], c['ref'], c['osha'], c['cleaning'], json.dumps({'path': c['path']})))
        rows = chunk_doc(c['doc_id'], c['title'], c['clean'], lane_weight(lane, src) * (0.5 + ls))
        db.executemany('insert into chunks values(?,?,?,?,?,?,?,?,?)', rows); stats['web_chunks'] += len(rows)
        if k % 5000 == 0: db.commit(); log('web chunked', k, stats['web_chunks'])
    db.commit(); del final, by_hash, winners

    # ---------- discord ----------
    d = sqlite3.connect(f'file:{DISCORD}?mode=ro', uri=True)
    names = {}
    for g, ch, h in d.execute('select guild_id, channel_id, header_json from captures'):
        hj = json.loads(h); names[(g, ch)] = (hj.get('guild', {}).get('name'), hj.get('channel', {}).get('category'), hj.get('channel', {}).get('name'))
    msgs = collections.defaultdict(list); seen = set()
    for vid, g, ch, mid, aid, role, ts, content in d.execute('select version_id,guild_id,channel_id,message_id,author_id,author_role,timestamp,content from messages'):
        seen.add((g, ch, mid))
        if content and content.strip(): msgs[(g, ch)].append((ts or '', mid, aid, role, content, 'captured', vid))
        else: stats['discord_empty_content'] += 1
    d.close(); log('discord captured channels', len(msgs))
    sd = sqlite3.connect(f'file:{SUPP_DISCORD}?mode=ro', uri=True)
    G = C = '221726893064454144'  # compare_increment.py restricts candidates to this guild/channel (KotOR Discord #general)
    for mid, psha, payload in sd.execute('select message_id,payload_sha256,payload_json from supplementary_missing_from_regular'):
        if (G, C, mid) in seen: stats['discord_supp_already_captured'] += 1; continue
        p = json.loads(payload); a = p.get('author') or {}
        content = p.get('content') or ''
        if not content.strip(): stats['discord_supp_empty'] += 1; continue
        seen.add((G, C, mid)); msgs[(G, C)].append((p.get('timestamp') or '', mid, a.get('id'), 'bot' if a.get('isBot') else 'human', content, 'supplementary-recovered', 'supp:' + psha[:16]))
        stats['discord_supp_added'] += 1
    sd.close(); log('discord supplementary added', stats['discord_supp_added'])

    pseud = {}
    def label(aid, role):
        if role == 'bot': return 'bot'
        if not aid: return 'member'
        if aid not in pseud:
            pseud[aid] = 'member-' + sha('trask-pseudonym\0' + aid)[:6]
        return pseud[aid]
    def parse_ts(t):
        try: return datetime.datetime.fromisoformat(t.replace('Z', '+00:00')).timestamp()
        except Exception: return None
    for (g, ch), lst in msgs.items():
        lst.sort(key=lambda m: (m[0], int(m[1]) if m[1].isdigit() else 0))
        gname, cat, cname = names.get((g, ch), (None, None, None))
        title = ' / '.join(x for x in (gname, cat, '#' + cname if cname else None) if x) or f'discord {g}/{ch}'
        texts = [f"[{m[0][:16].replace('T', ' ')}] {label(m[2], m[3])}: {m[4].strip()}" for m in lst]
        counts = [len(e.ids) for e in tok.encode_batch(texts, add_special_tokens=False)]
        win, wtok, last = [], 0, None
        def flush():
            nonlocal win, wtok
            if not win: return
            first = lst[win[0]]; lastm = lst[win[-1]]
            doc_id = 'd:' + sha(f'{g}\0{ch}\0{first[1]}')[:24]
            body = '\n'.join(texts[i] for i in win)
            origins = sorted({lst[i][5] for i in win})
            db.execute('insert into documents values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (doc_id, 'discord', 'discord:' + (gname or g), 'conversation-window', None, None, title, None, first[0], body, sha(body), lore(body), '+'.join(origins), f'captured.sqlite guild={g} channel={ch} messages={first[1]}..{lastm[1]} n={len(win)}', None, 'channel-window', json.dumps({'guild_id': g, 'channel_id': ch, 'first_message_id': first[1], 'last_message_id': lastm[1], 'first_ts': first[0], 'last_ts': lastm[0], 'messages': len(win)})))
            db.executemany('insert into discord_window_messages values(?,?,?,?,?,?)', [(doc_id, lst[i][1], g, ch, lst[i][5], lst[i][6]) for i in win])
            rows = chunk_doc(doc_id, title, body, lane_weight('discord', '') * (0.5 + lore(body)))
            db.executemany('insert into chunks values(?,?,?,?,?,?,?,?,?)', rows); stats['discord_chunks'] += len(rows); stats['discord_windows'] += 1
            win, wtok = [], 0
        for i, m in enumerate(lst):
            t = parse_ts(m[0])
            if win and (wtok + counts[i] > WINDOW_TOKENS or (t and last and t - last > WINDOW_GAP_S)): flush()
            win.append(i); wtok += counts[i]; last = t or last
        flush()
        stats['discord_messages'] += len(lst)
        if stats['discord_windows'] % 2000 < 50: db.commit()
    db.executemany('insert into author_pseudonyms values(?,?)', pseud.items())
    db.commit(); log('discord done', stats['discord_windows'], stats['discord_chunks'])

    counts = {
        'documents_by_lane_source': {f'{a}|{b}': n for a, b, n in db.execute('select lane,source,count(*) from documents group by 1,2')},
        'chunks_by_lane': dict(db.execute('select d.lane,count(*) from chunks c join documents d using(doc_id) group by 1')),
        'tokens_total': db.execute('select sum(token_count) from chunks').fetchone()[0],
        'dropped_by_reason': dict(db.execute('select reason,count(*) from dropped group by 1')),
    }
    db.execute('pragma wal_checkpoint(truncate)'); db.close()
    gen = {'generation': OUT.name, 'created_at': now(), 'policy': POLICY, 'model_for_embedding': 'BAAI/bge-small-en-v1.5 (Workers AI @cf/baai/bge-small-en-v1.5, pooling=cls)',
           'tokenizer_sha256': hashlib.sha256((MODEL / 'tokenizer.json').read_bytes()).hexdigest(),
           'inputs': {str(p): {'bytes': p.stat().st_size} for p in (WEB, SUPP_WEB, DISCORD, SUPP_DISCORD)},
           'excluded_sources': ['github'], 'stats': dict(stats), 'counts': counts, 'full_community_coverage': False, 'gaps': 'see GAPS.md / gaps.json'}
    (OUT / 'generation.json').write_text(json.dumps(gen, indent=2))
    log('done', json.dumps(counts))

if __name__ == '__main__':
    main()
