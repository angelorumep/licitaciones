"""
Contacto (web, correo y teléfono) de las empresas que ganan licitaciones.

Los datos abiertos solo traen el nombre de la ganadora. El contacto sale de dos sitios:

1. La ficha de cada licitación en el portal de Euskadi, que publica el correo y el
   teléfono de las empresas que se presentan.
2. La web de la propia empresa. Se prueba con las direcciones que encajan con su nombre
   y solo se da por buena si en ella aparece su razón social completa.

Solo se guardan contactos de empresas y entidades. Los de autónomos y particulares se
dejan fuera a propósito, porque el panel es una página pública.
"""
import html
import json
import re
import socket
import time
import unicodedata
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse
from urllib.robotparser import RobotFileParser

FICHERO = Path(__file__).resolve().parent / "contactos.json"
AGENTE = "Mozilla/5.0 (compatible; RastreadorLicitaciones/1.0)"
CAMPOS = ("web", "correo", "telefono")
VALE = 180     # días que se da por bueno un contacto encontrado
REINTENTO = 30  # días hasta volver a probar con una empresa sin contacto


# --------------------------------------------------------------- nombres ---
def plano(texto):
    t = unicodedata.normalize("NFD", (texto or "").lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


FORMAS = [("slu", r"s ?l ?u|s ?l unipersonal|sociedad limitada unipersonal"),
          ("sau", r"s ?a ?u|s ?a unipersonal|sociedad anonima unipersonal"),
          ("sll", r"s ?l ?l|sociedad limitada laboral"), ("sal", r"s ?a ?l|sociedad anonima laboral"),
          ("slp", r"s ?l ?p"), ("slne", r"s ?l ?n ?e"),
          ("scoop", r"s ?coop(?: ?(?:ltda|l|p|and|mad))?|sociedad cooperativa(?: limitada)?|koop ?(?:e|elk)"),
          ("sl", r"s ?l|sociedad limitada|sociedad de responsabilidad limitada"),
          ("sa", r"s ?a|sociedad anonima"), ("cb", r"c ?b"), ("aie", r"a ?i ?e"), ("sc", r"s ?c|s ?c ?p")]
ENTIDAD = re.compile(r"\b(ute|fundacion|fundazioa|asociacion|elkartea|club|federacion|universidad|cooperativa|"
                     r"camara|consorcio|instituto|colegio oficial|sociedad)\b")


def partir(nombre):
    """'Producciones Mic, S.L.' -> ('producciones mic', 'sl')."""
    t = plano(nombre)
    for forma, p in FORMAS:
        m = re.search(rf" (?:{p})$", t)
        if m:
            return t[:m.start()], forma
    return t, ""


def clave(nombre):
    return partir(nombre)[0]


def es_empresa(nombre, nif=""):
    nif = re.sub(r"^ES(?=[A-Z*])", "", re.sub(r"[^A-Z0-9*]", "", (nif or "").upper()))
    if nif:
        return bool(re.match(r"[A-HJNP-W]\d", nif))
    return bool(partir(nombre)[1] or ENTIDAD.search(plano(nombre)))


def correo_limpio(t):
    m = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", unquote(t or ""))
    return m.group(0).strip(".").lower() if m else ""


def telefono_limpio(t):
    """Solo teléfonos españoles de nueve cifras: '945 123 456'."""
    d = re.sub(r"\D", "", unquote(t or ""))
    d = re.sub(r"^(?:00)?0?34(?=[6789]\d{8}$)", "", d)
    return f"{d[:3]} {d[3:6]} {d[6:]}" if re.fullmatch(r"[6789]\d{8}", d) else ""


# ------------------------------------------------------------ lectura web ---
class Texto(HTMLParser):
    """Se queda con los trozos de texto y con los enlaces."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.trozos, self.enlaces, self.fuera, self.a = [], [], 0, None

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "template"):
            self.fuera += 1
        elif tag == "a":
            self.a = [dict(attrs).get("href") or "", ""]
            self.enlaces.append(self.a)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template"):
            self.fuera = max(0, self.fuera - 1)
        elif tag == "a":
            self.a = None

    def handle_data(self, d):
        d = " ".join(d.split())
        if d and not self.fuera:
            self.trozos.append(d)
            if self.a:
                self.a[1] += " " + d


def leer_html(t):
    p = Texto()
    p.feed(t)
    p.close()
    return p


def bajar(url, espera=15, tope=1_500_000):
    """Devuelve (dirección final, html). Vacío si no es una página."""
    pet = urllib.request.Request(url, headers={"User-Agent": AGENTE, "Accept": "text/html,*/*;q=0.5",
                                               "Accept-Language": "es,eu;q=0.8,en;q=0.5"})
    with urllib.request.urlopen(pet, timeout=espera) as r:
        if "html" not in (r.headers.get("Content-Type") or "html"):
            return r.geturl(), ""
        return r.geturl(), r.read(tope).decode(r.headers.get_content_charset() or "utf-8", "replace")


def permitido(raiz, memoria={}):
    """Respeta el robots.txt de cada web."""
    if raiz not in memoria:
        r = RobotFileParser()
        try:
            pet = urllib.request.Request(raiz + "/robots.txt", headers={"User-Agent": AGENTE})
            with urllib.request.urlopen(pet, timeout=15) as f:
                r.parse(f.read(500_000).decode("utf-8", "replace").splitlines())
        except urllib.error.HTTPError as e:
            r.parse(["User-agent: *", "Disallow: /"] if e.code in (401, 403) else [])
        except (OSError, ValueError):
            r.parse([])
        memoria[raiz] = r
    return lambda url: memoria[raiz].can_fetch(AGENTE, url)


# ------------------------------------------------------- ficha de Euskadi ---
ETIQUETAS = {"razon social": "nombre", "cif": "nif", "nif": "nif", "cif nif": "nif", "lote": "lote",
             "telefono": "telefono", "telefono 1": "telefono", "telefono 2": "telefono2",
             "email": "correo", "correo electronico": "correo", "web": "web", "pagina web": "web",
             "direccion web": "web", "fecha registro": "fin"}
OTRAS = {"clasificacion", "es pyme", "sede social union europea", "codigo nuts", "provincia", "municipio",
         "direccion postal", "codigo postal", "fax", "pais"}
CIERRES = re.compile(r"^(empresa adjudicataria|adjudicacion|oferta adjudicataria|contrato|documentos resolucion|"
                     r"n o? ?de licitadores presentados.*|resolucion definitiva.*)$")


def leer_ficha(texto):
    """Empresas que se presentan, con su contacto, de una ficha del portal de Euskadi.

    Solo mira el apartado «Empresas Licitadoras»: en el resto de la ficha hay correos y
    teléfonos del organismo que no hay que confundir con los de las empresas."""
    empresas, dentro, actual, campo = [], False, None, None
    trozos = []
    for t in leer_html(texto).trozos:
        izq, dos, der = t.partition(":")
        if dos and der.strip() and plano(izq) in ETIQUETAS:
            trozos += [izq, der.strip()]
        elif t.strip(" :"):
            trozos.append(t.strip(" :"))
    for t in trozos:
        p = plano(t)
        if p == "empresas licitadoras":
            dentro, actual, campo = True, None, None
        elif CIERRES.match(p):
            dentro, actual, campo = False, None, None
        elif not dentro:
            continue
        elif p in ETIQUETAS:
            campo = ETIQUETAS[p]
            if campo == "nombre":
                actual = {}
                empresas.append(actual)
            elif campo == "fin":
                actual = campo = None
        elif p in OTRAS:
            campo = None
        elif campo and actual is not None:
            actual.setdefault(campo, t)
            campo = None
    salida = []
    for e in empresas:
        if e.get("nombre"):
            salida.append({"nombre": e["nombre"], "nif": e.get("nif", ""), "lote": e.get("lote", ""),
                           "correo": correo_limpio(e.get("correo")), "web": e.get("web", ""),
                           "telefono": telefono_limpio(e.get("telefono")) or telefono_limpio(e.get("telefono2"))})
    return salida


# -------------------------------------------------------- web de la empresa ---
# Correos que no dicen cuál es la web de la empresa.
GENERICOS = re.compile(r"(^|\.)(gmail|googlemail|hotmail|outlook|live|yahoo|ymail|icloud|me|msn|aol|gmx|protonmail|"
                       r"proton|telefonica|movistar|telefonicaempresas|euskalnet|euskaltel|terra|ono|orange|"
                       r"vodafone|jazztel|wanadoo|arrakis|ya|mixmail|infonegocio|teleline|retena)\.(com|es|net|eu|org|me)$")
COMUNES = set("""producciones servicios grupo suministros instalaciones montajes sonido eventos comunicacion
viajes limpiezas sistemas soluciones ingenieria construcciones obras proyectos consultores consultoria
tecnologia tecnologias audiovisuales audiovisual iluminacion espectaculos actividades gestion integral
integrales global general nueva nuevo sociedad empresa compania telecomunicaciones informatica seguridad
electricidad mantenimiento desarrollo marketing publicidad promociones musicales formacion centro taller
talleres estudio estudios arquitectura diseno impresion digital digitales imagen musica cultura cultural
deportes ocio turismo logistica transportes alquiler carpas stands ferias congresos""".split())
VACIAS = {"de", "del", "la", "las", "el", "los", "y", "e", "en", "para", "the", "and", "i", "eta"}
EN_VENTA = re.compile(r"dominio (?:esta |se )?(?:en venta|vende)|domain (?:is |may be )?for sale|buy this domain|"
                      r"parked (?:free|domain)|pagina en construccion|dominio (?:registrado|aparcado)|parking domain")


def candidatos(nombre):
    base = [p for p in clave(nombre).split() if p != "ute"]
    llenas = [p for p in base if p not in VACIAS]
    listas = [base, llenas, llenas[:3], llenas[:2]]
    if llenas and len(llenas[0]) > 3 and llenas[0] not in COMUNES:
        listas.append(llenas[:1])
    propias = [p for p in llenas if p not in COMUNES]
    if propias:
        listas.append(propias[:2])
    nombres = []
    for l in listas:
        for union in ("", "-"):
            n = union.join(l)
            if 3 < len(n) <= 40 and n not in nombres and n not in COMUNES:
                nombres.append(n)
    return [n + s for n in nombres for s in (".com", ".es", ".eus", ".net")]


def existe(dominio):
    for h in (dominio, "www." + dominio):
        try:
            socket.getaddrinfo(h, 443, type=socket.SOCK_STREAM)
            return True
        except OSError:
            continue
    return False


def se_parece(dominio, nombre):
    """El dominio lleva alguna palabra propia del nombre o sus iniciales."""
    raiz = re.sub(r"[^a-z0-9]", "", dominio.lower().rsplit(".", 1)[0])
    palabras = [p for p in clave(nombre).split() if p not in VACIAS]
    iniciales = "".join(p[0] for p in palabras)
    return any(len(p) > 3 and p not in COMUNES and p in raiz for p in palabras) or (
        len(iniciales) > 2 and raiz.startswith(iniciales)) or "".join(palabras[:2]) in raiz


def firma(nombre):
    """Expresión que reconoce la razón social completa en un texto ya aplanado."""
    base, forma = partir(nombre)
    if not base or (not forma and len(base.split()) < 2):
        return None
    grupo = {"slu": "sl", "sau": "sa"}.get(forma, forma)
    formas = "|".join(p for f, p in FORMAS if {"slu": "sl", "sau": "sa"}.get(f, f) == grupo)
    return re.compile(rf"\b{re.escape(base)}" + (rf" (?:{formas})\b" if forma else r"\b"))


def ordenar_correos(correos, dominio):
    def nota(c):
        local, _, d = c.partition("@")
        return (not d.endswith(dominio),
                bool(re.match(r"(dpo|dpd|rgpd|lopd|gdpr|privacidad|protecciondedatos|noreply|no-reply|webmaster|abuse)", local)),
                not re.match(r"(info|contact|contacto|hola|hello|kaixo|comercial|administracion|oficina|general)", local),
                len(local))
    buenos = [c for c in dict.fromkeys(correos) if c and not re.search(
        r"\.(png|jpe?g|gif|svg|webp|css|js)$|@(example|ejemplo|dominio|domain|email|correo|sentry|wixpress)", c)]
    return sorted(buenos, key=nota)


def mirar_web(dominio, nombre, exigir):
    """Lee la portada y las páginas legal y de contacto. Devuelve None si no es la de la empresa."""
    portada = None
    for raiz in (f"https://www.{dominio}", f"https://{dominio}", f"http://www.{dominio}"):
        try:
            if not permitido(raiz)(raiz + "/"):
                return None
            portada = bajar(raiz + "/")
            break
        except (OSError, ValueError):
            continue
    if not portada or not portada[1]:
        return None
    final, pagina = portada
    p = leer_html(pagina)
    texto = plano(" ".join(p.trozos))
    if EN_VENTA.search(texto):
        return None
    host = urlparse(final).netloc
    puede = permitido(f"{urlparse(final).scheme}://{host}")
    paginas, vistas = [p], {final}
    interes = []
    for href, rotulo in p.enlaces:
        u = urljoin(final, href.strip()).split("#")[0]
        t = plano(href + " " + rotulo)
        if urlparse(u).netloc != host or u in vistas or not u.startswith("http"):
            continue
        orden = 0 if re.search(r"\b(aviso legal|legal|lege|imprint)\b", t) else 1 if re.search(
            r"\b(contact\w*|kontaktu\w*)\b", t) else 2 if re.search(r"\b(privacidad|privacy|pribatutasun\w*)\b", t) else None
        if orden is not None:
            vistas.add(u)
            interes.append((orden, len(interes), u))
    for _, _, u in sorted(interes)[:4]:
        try:
            if puede(u):
                paginas.append(leer_html(bajar(u)[1]))
        except (OSError, ValueError):
            continue
    patron = firma(nombre)
    seguro = bool(patron) and any(patron.search(plano(" ".join(x.trozos))) for x in paginas)
    if exigir and not seguro:
        return None
    dom = re.sub(r"^www\.", "", host)
    correos, telefonos = [], []
    for x in paginas:
        for href, _ in x.enlaces:
            if href.lower().startswith("mailto:"):
                correos.append(correo_limpio(href[7:]))
            elif href.lower().startswith("tel:"):
                telefonos.append(telefono_limpio(href[4:]))
        junto = " ".join(x.trozos)
        correos += [correo_limpio(c) for c in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", junto)]
        telefonos += [telefono_limpio(m) for m in re.findall(
            r"(?i)(?:tel[eé]?f?o?n?o?s?|tfno?|tlfn?o?|tel)\.?\s*:?\s*((?:\(?\+?\s?34\)?[\s.-]*)?[6789](?:[\s.-]?\d){8})\b", junto)]
    # Los demás correos de la página pueden ser de un proveedor: solo valen los de su dominio o los genéricos.
    correos = [c for c in ordenar_correos(correos, dom) if c.endswith("@" + dom) or c.endswith("." + dom)
               or GENERICOS.search(c.split("@")[1])]
    return {"web": f"{urlparse(final).scheme}://{host}/", "correo": correos[0] if correos else "",
            "telefono": next(filter(None, telefonos), ""), "seguro": seguro}


def buscar_web(nombre, correo="", web=""):
    """Web de una empresa: la que declara, la de su correo o la que encaja con su nombre."""
    dados = []
    if web:
        dados.append(urlparse(web if "//" in web else "https://" + web).netloc)
    if correo and not GENERICOS.search(correo.split("@")[1]):
        dados.append(correo.split("@")[1])
    for d in dict.fromkeys(re.sub(r"^www\.", "", d.lower()) for d in dados if d):
        r = mirar_web(d, nombre, exigir=False)
        # El correo puede ser de una gestoría o de otra marca: sin la razón social, al menos que se parezca.
        if r and (r["seguro"] or se_parece(d, nombre)):
            return r
    if not firma(nombre) or clave(nombre).startswith("ute "):
        return None
    for d in candidatos(nombre):
        if existe(d):
            r = mirar_web(d, nombre, exigir=True)
            if r:
                return r
    return None


# ------------------------------------------------------------------ guardar ---
def cargar():
    try:
        d = json.loads(FICHERO.read_text(encoding="utf-8"))
        return {"empresas": d["empresas"], "fichas": d["fichas"]}
    except (OSError, ValueError, KeyError):
        return {"empresas": {}, "fichas": {}}


def guardar(d):
    tmp = FICHERO.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(FICHERO)


def es_euskadi(url):
    return urlparse(url or "").netloc.lower() in ("www.contratacion.euskadi.eus", "contratacion.euskadi.eus")


def actualizar(licitaciones, minutos=20, avisar=print, pausa=0.6):
    """Completa el contacto de las ganadoras de las licitaciones que recibe, primero lo más reciente."""
    fin = time.monotonic() + minutos * 60
    d, hoy = cargar(), date.today()
    hace = lambda dias: (hoy - timedelta(days=dias)).isoformat()
    cuenta = {"fichas": 0, "fallos": 0, "con_web": 0, "probadas": 0}

    orden = sorted(licitaciones, key=lambda x: x["resuelto"] or x["actualizado"], reverse=True)
    puede = None
    for x in orden:
        if not es_euskadi(x["url"]) or time.monotonic() > fin - minutos * 24:  # deja tiempo para las webs
            continue
        if d["fichas"].get(x["id"], {}).get("actualizado") == x["actualizado"]:
            continue
        try:
            puede = puede or permitido("https://www.contratacion.euskadi.eus")
            if not puede(x["url"]):
                continue
            empresas = leer_ficha(bajar(x["url"], 40, 6_000_000)[1])
        except (OSError, ValueError):
            cuenta["fallos"] += 1
            if cuenta["fallos"] > 8:
                break
            continue
        cuenta["fichas"] += 1
        d["fichas"][x["id"]] = {"actualizado": x["actualizado"], "empresas": [
            {"nombre": e["nombre"] if es_empresa(e["nombre"], e["nif"]) else "", "lote": e["lote"]} for e in empresas]}
        for e in empresas:
            k = clave(e["nombre"])
            if not es_empresa(e["nombre"], e["nif"]):
                d["empresas"][k] = {"persona": True, "visto": hoy.isoformat()}
                continue
            v = d["empresas"].get(k, {})
            for c in ("correo", "telefono"):
                if e[c]:
                    v[c] = e[c]
            if e["web"] and not v.get("web"):
                v["declarada"] = e["web"]
            v.setdefault("visto", "")
            d["empresas"][k] = v
        time.sleep(pausa)
    guardar(d)
    avisar(f"Fichas de Euskadi leídas: {cuenta['fichas']} ({cuenta['fallos']} sin respuesta)")

    faltan, nombres = [], {}
    for x in orden:
        for r in x["resultados"]:
            for g in r["ganadores"]:
                k = clave(g)
                v = d["empresas"].get(k, {})
                if k in nombres or v.get("persona") or not (v.get("correo") or v.get("telefono") or es_empresa(g)):
                    continue
                nombres[k] = g
                if (v.get("probada") or "") <= hace(VALE if v.get("web") else REINTENTO):
                    faltan.append(k)

    def una(k):
        if time.monotonic() > fin:
            return k, False
        v = d["empresas"].get(k, {})
        try:
            return k, buscar_web(nombres[k], v.get("correo", ""), v.get("declarada", ""))
        except Exception:  # una web rara no puede parar a las demás
            return k, None

    with ThreadPoolExecutor(8) as grupo:
        for k, r in grupo.map(una, faltan):
            if r is False:
                continue
            cuenta["probadas"] += 1
            v = d["empresas"].setdefault(k, {})
            v["probada"] = hoy.isoformat()
            if r:
                cuenta["con_web"] += 1
                v["web"] = r["web"]
                # Lo que dice la ficha oficial manda sobre lo que se lee en su web.
                for c in ("correo", "telefono"):
                    if r[c] and r["seguro"] and not v.get(c):
                        v[c] = r[c]
    guardar(d)
    con = [d["empresas"].get(k, {}) for k in nombres]
    avisar(f"Empresas ganadoras: {len(con)}. " + ", ".join(
        f"con {c}: {sum(bool(v.get(c)) for v in con)}" for c in CAMPOS) + f". Probadas ahora: {cuenta['probadas']}.")
    return cuenta


def anadir(datos):
    """Pone en los datos del panel el contacto de cada ganadora y quién más se presentó."""
    d = cargar()
    contactos = {}
    for x in datos["licitaciones"]:
        ficha = d["fichas"].get(x["id"], {}).get("empresas") or []
        x["presentadas"] = [[html.unescape(e["nombre"]), e["lote"]] for e in ficha]
        for r in x["resultados"]:
            for g in r["ganadores"]:
                v = d["empresas"].get(clave(g), {})
                if v.get("persona"):
                    contactos[g] = {"persona": True}
                elif any(v.get(c) for c in CAMPOS):
                    contactos[g] = {c: v[c] for c in CAMPOS if v.get(c)}
                elif es_empresa(g):
                    contactos[g] = {}
    datos["contactos"] = contactos
    return datos
