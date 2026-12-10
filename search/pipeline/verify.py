"""Query the live trask-search Worker, check results against collection.sqlite, and write receipts."""
import datetime, hashlib, json, pathlib, sqlite3, sys, urllib.request
GEN = pathlib.Path(sys.argv[1]); BASE = 'https://trask-search.bocloud.workers.dev'
TOKEN = (pathlib.Path.home() / '.config/trask-search/token').read_text().strip()
QUERIES = ['kolto harvesting Manaan Selkath', 'Hrakert Rift firaxa sharks', 'how do I install TSLRCM and M4-78 together',
           'Revan memory loss Bastila Star Forge', 'HK-47 assassination protocols', 'speedrun route skip Taris']
def call(path, body=None, auth=True):
    h = {'content-type': 'application/json', 'user-agent': 'trask-search-verify/1'}
    if auth: h['authorization'] = 'Bearer ' + TOKEN
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None, method='POST' if body is not None else 'GET', headers=h)
    try:
        with urllib.request.urlopen(req, timeout=60) as r: return r.status, json.load(r)
    except urllib.error.HTTPError as e: return e.code, None
db = sqlite3.connect(f'file:{GEN / "collection.sqlite"}?mode=ro', uri=True)
health = call('/health', auth=False)[1]
unauth = call('/search', {'query': 'kolto'}, auth=False)[0]
out = []
for q in QUERIES:
    st, res = call('/search', {'query': q, 'k': 5})
    rows = []
    for r in (res or {}).get('results', []):
        row = db.execute('select c.text, d.lane, d.source, d.url from chunks c join documents d using(doc_id) where c.chunk_id=?', (r['id'],)).fetchone()
        rows.append({'id': r['id'], 'score': round(r['score'], 4), 'lane': r['lane'], 'source': r['source'], 'title': r['title'], 'url': r['url'],
                     'hydrated_text_matches_collection': bool(row) and (row[0].startswith(r['text']) if r.get('text_truncated') else row[0] == r['text']),
                     'snippet': r['text'][:160].replace('\n', ' ')})
    out.append({'query': q, 'status': st, 'results': rows})
st_r, ret = call('/retrieve', {'query': QUERIES[0], 'limit': 3})
up = sqlite3.connect(GEN / 'upload-progress.sqlite')
uploaded = up.execute('select count(*), sum(tokens) from uploaded').fetchone()
by_lane = dict(up.execute('select lane, count(*) from uploaded group by 1'))
total_chunks = db.execute('select count(*) from chunks').fetchone()[0]
now = datetime.datetime.now(datetime.timezone.utc).isoformat()
ver = {'at': now, 'endpoint': BASE, 'health': health, 'unauthenticated_search_status': unauth, 'retrieve_status': st_r, 'retrieve_evidence_count': len((ret or {}).get('evidence', [])),
       'queries': out, 'all_hydration_matches': all(r['hydrated_text_matches_collection'] for q in out for r in q['results']),
       'not_verified': ['answer quality beyond reading the top results by eye', 'chunks that are not uploaded yet']}
(GEN / 'semantic-verification.json').write_text(json.dumps(ver, indent=2))
emb = {'at': now, 'index': 'trask-consolidated', 'model': '@cf/baai/bge-small-en-v1.5 pooling=cls (384 dims, cosine)', 'collection_chunks': total_chunks,
       'uploaded_chunks': uploaded[0], 'uploaded_tokens': uploaded[1], 'uploaded_by_lane': by_lane, 'index_reported_vectors': (health or {}).get('vectors'),
       'complete': uploaded[0] == total_chunks}
(GEN / 'embedding-complete.json' if emb['complete'] else GEN / 'embedding-status.json').write_text(json.dumps(emb, indent=2))
print(json.dumps({'embedding': emb, 'unauth': unauth, 'retrieve': st_r, 'hydration_ok': ver['all_hydration_matches']}, indent=1))
for q in out:
    print('\n#', q['query'], q['status'])
    for r in q['results']: print(f"  {r['score']} [{r['lane']}/{r['source']}] {r['title'][:70]} :: {r['snippet'][:110]}")
