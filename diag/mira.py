import sys, re, json, collections, unicodedata
sys.path.insert(0, ".")
import licitaciones as L
def pl(t): return re.sub(r"[^a-z0-9]+", " ", unicodedata.normalize("NFD", t or "").encode("ascii", "ignore").decode().lower()).strip()
db = L.abrir(); cfg = L.leer_config()
D = L.listado(db, cfg); V = [x for x in D if x["nivel"] != "baja"]
print("total", len(D), "visibles", len(V), collections.Counter(x["fase"] for x in V))
print("prefijos", collections.Counter(re.sub(r"\d+$", "N", x["id"]) for x in D))
print("bajas", db.execute("SELECT count(*) FROM bajas").fetchone()[0], "bajas de las guardadas", db.execute("SELECT count(*) FROM bajas b JOIN licitaciones l ON l.id=b.id").fetchone()[0])
F = [dict(r) for r in db.execute("SELECT l.id,l.expediente,l.organo,l.padre,l.titulo,l.estado,l.publicado,l.limite,l.actualizado,l.visto,l.url,l.nivel,b.cuando FROM licitaciones l LEFT JOIN bajas b ON b.id=l.id")]
for n, k in (("expediente+organo", lambda x: (pl(x["expediente"]), pl(x["organo"]))), ("url", lambda x: x["url"]), ("titulo+organo", lambda x: (pl(x["titulo"]), pl(x["organo"])))):
    g = collections.defaultdict(list)
    for x in F: g[k(x)].append(x)
    r = [v for v in g.values() if len({x["id"] for x in v}) > 1]
    v2 = [v for v in r if sum(x["nivel"] in ("alta", "media") for x in v) > 1]
    print("\n##", n, "repetidos", len(r), "de los que encajan", len(v2))
    for v in v2[:25]:
        for x in v: print("  ", x["id"].split("/")[-2][:14], x["id"].split("/")[-1], x["estado"], x["publicado"], x["limite"][:10], "act", x["actualizado"][:16], "visto", x["visto"][:16], "baja", (x["cuando"] or "-")[:16], x["expediente"], "|", x["organo"][:40], "|", x["titulo"][:70])
        print()
