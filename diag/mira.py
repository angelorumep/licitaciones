import sys, re, json, copy
from datetime import datetime
sys.path.insert(0, ".")
import licitaciones as L
db = L.abrir(); cfg = L.leer_config(); el = set(cfg["provincias"]); hoy = datetime.now(); ah = hoy.strftime("%Y-%m-%dT%H:%M")
F = [dict(r) for r in db.execute("SELECT * FROM licitaciones")]
F = [x for x in F if L.en_zona(json.loads(x["zona"]), el)]
def sale(c): 
    k = L.Clasificador(c); r = {}
    for x in F: r[x["id"]] = k(L.texto_de({"titulo": x["titulo"], "lotes": json.loads(x["lotes"])}), json.loads(x["cpv"]))
    return r
base = sale(cfg); V = ("alta", "media")
def prueba(nombre, normales=(), materias=()):
    c = copy.deepcopy(cfg)
    for w in normales:
        c["palabras"]["debiles"] = [d for d in c["palabras"]["debiles"] if d != w]; c["palabras"]["normales"].append(w)
    for m in materias: c["materias"].append(m)
    n = sale(c); m = [x for x in F if n[x["id"]][1] in V and base[x["id"]][1] not in V]
    a = [x for x in m if L.fase(x, ah, hoy) == "abierta"]
    print("##", nombre, "| nuevas abiertas", len(a), "| en todo lo leido", len(m))
    for x in a: print("  -", x["limite"][:10], x["importe"], json.loads(x["cpv"])[:2], x["organo"][:40], "|", x["titulo"][:190])
prueba("dinamizacion", ["dinamizacion"]); prueba("procesos participativos", ["proceso participativo", "participacion infantil", "infancia y la adolescencia", "infancia y adolescencia"])
prueba("escenario", ["escenario"]); prueba("festival carpa", ["festival", "carpa"])
prueba("publicidad 79341", (), [{"cpv": "79341", "nombre": "Publicidad y campañas", "nivel": "media"}]); prueba("campaña 793414", (), [{"cpv": "793414", "nombre": "Campañas de publicidad", "nivel": "media"}])
prueba("asistencia tecnica normal", ["asistencia tecnica"])
for x in F:
    if x["id"].endswith("/21205132"): print("  > FICHA", x["url"], x["importe"], x["limite"], x["expediente"], x["documentos"][:400])
