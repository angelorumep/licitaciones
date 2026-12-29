import sys, re, json, collections, unicodedata
from datetime import datetime
sys.path.insert(0, ".")
import licitaciones as L
def pl(t): return re.sub(r"[^a-z0-9]+", " ", unicodedata.normalize("NFD", t or "").encode("ascii", "ignore").decode().lower()).strip()
db = L.abrir(); cfg = L.leer_config(); el = set(cfg["provincias"])
print("AJUSTES", [tuple(r) for r in db.execute("SELECT * FROM ajustes") if "correo" not in r[0]])
F = [dict(r) for r in db.execute("SELECT * FROM licitaciones")]; hoy = datetime.now(); ah = hoy.strftime("%Y-%m-%dT%H:%M")
for x in F: x["f"] = L.fase(x, ah, hoy); x["z"] = L.en_zona(json.loads(x["zona"]), el); x["tx"] = pl(L.texto_de({"titulo": x["titulo"], "lotes": json.loads(x["lotes"])}))
print("TOTAL", len(F), "en zona", sum(x["z"] for x in F), collections.Counter((x["f"], x["nivel"]) for x in F if x["z"] and x["f"] == "abierta"))
def lin(x): return " ; ".join(str(v) for v in (x["nivel"], x["puntos"], x["f"], x["publicado"], x["limite"][:10], x["zona"], x["cpv"], x["motivos"], x["organo"][:45], x["padre"][:30], x["titulo"][:150], x["importe"], "z" if x["z"] else "fuera"))
print("\n## LA BUSCADA")
for x in F:
    if "infancia" in x["tx"] and ("foro" in x["tx"] or "participa" in x["tx"]): print("  >", x["id"].split("/")[-1], lin(x), "act", x["actualizado"], "visto", x["visto"])
A = [x for x in F if x["z"] and x["f"] == "abierta"]
P = ["dinamiza[a-z]*", "participa[a-z]*", "infan[a-z]*", "adolescen[a-z]*", "juven[a-z]*|joven[a-z]*", "taller(es)?", "campanas?", "comunicacion", "animacion", "sensibiliza[a-z]*", "foros?", "cultural(es)?", "divulga[a-z]*", "interactiv[a-z]*", "multimedia", "museogra[a-z]*|museo", "asistencia tecnica", "ludic[a-z]*", "fiestas?", "gazte[a-z]*", "haur[a-z]*"]
print("\n## PALABRAS (abiertas en zona que hoy no salen: baja o nada)")
for p in P:
    r = re.compile(rf"\b(?:{p})\b"); t = [x for x in A if x["nivel"] not in ("alta", "media") and r.search(x["tx"])]
    print("  *", p, "abiertas", len(t), "todas", sum(1 for x in F if x["z"] and x["nivel"] not in ("alta", "media") and r.search(x["tx"])))
r = re.compile(r"\b(?:dinamiza[a-z]*|participa[a-z]*|infan[a-z]*|adolescen[a-z]*|juven[a-z]*|taller(?:es)?|animacion|sensibiliza[a-z]*|foros?|divulga[a-z]*|interactiv[a-z]*|multimedia|museogra[a-z]*|ludic[a-z]*|fiestas?|gazte[a-z]*|haur[a-z]*|asistencia tecnica)\b")
print("\n## LISTA")
for x in sorted(A, key=lambda x: x["limite"]):
    if x["nivel"] not in ("alta", "media") and r.search(x["tx"]): print("  -", x["nivel"], x["limite"][:10], x["importe"], ",".join(json.loads(x["cpv"])[:2]), "|", x["organo"][:35], "|", x["titulo"][:170], "|", sorted({m.group(0) for m in r.finditer(x["tx"])}))
