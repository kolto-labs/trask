"""Resumable loader: send chunks (highest priority first) to trask-search /admin/upsert.

usage: upload.py GEN_DIR --max-total N [--discord-share 0.18] [--batch 50]
Progress lives in GEN_DIR/upload-progress.sqlite; reruns skip confirmed chunks.
Stops cleanly on quota/limit errors and records why.
"""
import argparse, datetime, zlib, json, pathlib, sqlite3, sys, time, urllib.request, urllib.error

URL = 'https://trask-search.bocloud.workers.dev/admin/upsert'
TOKEN = (pathlib.Path.home() / '.config/trask-search/token').read_text().strip()

def utf8_cap(s, n):
    b = s.encode('utf-8')
    if len(b) <= n: return s, False
    return b[:n].decode('utf-8', 'ignore'), True

def post(items):
    req = urllib.request.Request(URL, data=json.dumps({'items': items}).encode(), method='POST',
                                 headers={'authorization': 'Bearer ' + TOKEN, 'content-type': 'application/json', 'user-agent': 'trask-search-loader/1'})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('gen'); ap.add_argument('--max-total', type=int, required=True)
    ap.add_argument('--discord-share', type=float, default=0.18); ap.add_argument('--batch', type=int, default=50)
    ap.add_argument('--shard', default='0/1', help='k/n: only send chunks whose crc32(id) %% n == k')
    a = ap.parse_args()
    gen = pathlib.Path(a.gen)
    src = sqlite3.connect(f'file:{gen / "collection.sqlite"}?mode=ro', uri=True)
    prog = sqlite3.connect(gen / 'upload-progress.sqlite', timeout=120)
    sk, sn = (int(x) for x in a.shard.split('/'))
    mine = lambda cid: zlib.crc32(cid.encode()) % sn == sk
    prog.executescript('CREATE TABLE IF NOT EXISTS uploaded(chunk_id TEXT PRIMARY KEY, lane TEXT, tokens INTEGER, at TEXT, mutation_id TEXT);'
                       'CREATE TABLE IF NOT EXISTS runs(at TEXT, max_total INTEGER, sent INTEGER, stopped TEXT);')
    done = {r[0] for r in prog.execute('select chunk_id from uploaded')}
    have = len(done)
    budget = a.max_total - have
    if budget <= 0:
        print(json.dumps({'already_uploaded': have, 'max_total': a.max_total})); return
    want_discord = max(0, int(a.max_total * a.discord_share) - prog.execute("select count(*) from uploaded where lane='discord'").fetchone()[0])
    q = '''select c.chunk_id, c.text, c.token_count, d.lane, d.source, d.title, d.url, d.date, d.doc_id from chunks c join documents d using(doc_id)
           where d.lane=? order by c.priority desc, c.chunk_id'''
    def pick(lane, n):
        out = []
        for row in src.execute(q, (lane,)):
            if len(out) >= n: break
            if row[0] not in done and mine(row[0]): out.append(row)
        return out
    disc = pick('discord', min(want_discord, budget))
    web = pick('web', budget - len(disc))
    rows = sorted(web + disc, key=lambda r: 0)  # keep priority order within each lane
    print(json.dumps({'already': have, 'to_send': len(rows), 'web': len(web), 'discord': len(disc)}), flush=True)
    sent, stopped = 0, 'complete'
    for i in range(0, len(rows), a.batch):
        batch = rows[i:i + a.batch]
        items = []
        for cid, text, ntok, lane, source, title, url, date, doc_id in batch:
            t, trunc = utf8_cap(text, 7000)
            md = {'lane': lane, 'source': (source or '')[:120], 'title': (title or '')[:300], 'doc_id': doc_id, 'text': t}
            if url: md['url'] = url[:500]
            if date: md['date'] = str(date)[:40]
            if trunc: md['truncated'] = True
            items.append({'id': cid, 'text': text, 'metadata': md})
        for attempt in range(5):
            try:
                res = post(items); break
            except urllib.error.HTTPError as e:
                body = e.read()[:400].decode('utf-8', 'replace')
                if e.code in (429, 500, 502, 503) and attempt < 4 and 'neuron' not in body.lower() and '4006' not in body:
                    time.sleep(5 * (attempt + 1)); continue
                stopped = f'http {e.code}: {body}'; res = None; break
            except Exception as e:
                if attempt < 4: time.sleep(5 * (attempt + 1)); continue
                stopped = f'error: {e}'; res = None
        if not res or not res.get('ok'):
            if stopped == 'complete': stopped = f'bad response: {res}'
            break
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        prog.executemany('insert or replace into uploaded values(?,?,?,?,?)', [(r[0], r[3], r[2], now, res.get('mutationId')) for r in batch])
        prog.commit(); sent += len(batch)
        if (i // a.batch) % 20 == 0: print(json.dumps({'sent': sent, 'of': len(rows)}), flush=True)
    prog.execute('insert into runs values(?,?,?,?)', (datetime.datetime.now(datetime.timezone.utc).isoformat(), a.max_total, sent, stopped)); prog.commit()
    print(json.dumps({'sent': sent, 'stopped': stopped, 'total_uploaded': have + sent}), flush=True)
    if stopped != 'complete': sys.exit(2)

if __name__ == '__main__':
    main()
