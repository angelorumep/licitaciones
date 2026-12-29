#!/usr/bin/env python3
"""
Rastreador de licitaciones para audiovisuales, eventos y stands.

Lee los datos abiertos de la Plataforma de Contratación del Sector Público
(los dos ficheros oficiales: perfiles alojados en la plataforma y plataformas
autonómicas agregadas), se queda con las provincias elegidas y puntúa cada
licitación según las palabras y materias de config.json.

    python licitaciones.py                       abre el panel en el navegador
    python licitaciones.py actualizar            busca novedades sin abrir nada
    python licitaciones.py actualizar --correo   ... y envía el resumen por correo
    python licitaciones.py importar FICHERO      carga un .zip o .atom ya descargado
    python licitaciones.py publicar CARPETA      crea la versión web del panel
    python licitaciones.py contactos             busca web, correo y teléfono de las ganadoras
    python licitaciones.py correo                envía por correo las que no se han avisado
    python licitaciones.py programar             enseña cómo lanzarlo cada mañana

No necesita instalar nada aparte de Python 3.9 o posterior.
"""
import argparse
import copy
import gzip
import html
import io
import json
import os
import re
import shutil
import smtplib
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
import zipfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urljoin, urlparse

import contactos

CARPETA = Path(__file__).resolve().parent
BASE = CARPETA / "licitaciones.db"
CONFIG = CARPETA / "config.json"
PANEL = CARPETA / "panel.html"
PUERTO = 8765
AGENTE = "Mozilla/5.0 (compatible; RastreadorLicitaciones/1.0)"

# ---------------------------------------------------------------- fuentes ---
SERVIDORES = ("https://contrataciondelsectorpublico.gob.es", "https://contrataciondelestado.es")
FUENTES = {
    "agregadas": ("Plataformas autonómicas",
                  "/sindicacion/sindicacion_1044/PlataformasAgregadasSinMenores.atom"),
    "estado": ("Plataforma del Estado",
               "/sindicacion/sindicacion_643/licitacionesPerfilesContratanteCompleto3.atom"),
}

# ------------------------------------------------------------- territorio ---
PROVINCIAS = {
    "ES213": "Bizkaia", "ES212": "Gipuzkoa", "ES211": "Álava", "ES412": "Burgos",
    "ES230": "La Rioja", "ES130": "Cantabria", "ES220": "Navarra", "ES243": "Zaragoza",
    "ES241": "Huesca", "ES242": "Teruel", "ES413": "León", "ES414": "Palencia",
    "ES416": "Segovia", "ES417": "Soria", "ES419": "Zamora", "ES418": "Valladolid",
    "ES411": "Ávila", "ES415": "Salamanca",
}
REGIONES = {"ES21": "País Vasco", "ES24": "Aragón", "ES41": "Castilla y León",
            "ES13": "Cantabria", "ES22": "Navarra", "ES23": "La Rioja"}
UNICAS = {"ES13": "ES130", "ES22": "ES220", "ES23": "ES230"}
POSTALES = {"01": "ES211", "20": "ES212", "48": "ES213", "31": "ES220", "26": "ES230",
            "22": "ES241", "44": "ES242", "50": "ES243", "39": "ES130", "05": "ES411",
            "09": "ES412", "24": "ES413", "34": "ES414", "37": "ES415", "40": "ES416",
            "42": "ES417", "47": "ES418", "49": "ES419"}
# De quién es cada portal. Sirve para no perder, por ejemplo, el stand de
# Euskadi en FITUR, que consta como ejecutado en Madrid.
PORTALES = {"bilbao.eus": "ES213", "euskadi.eus": "ES21", "euskadi.net": "ES21",
            "navarra.es": "ES220", "larioja.org": "ES230", "logrono.es": "ES230",
            "zaragoza.es": "ES243", "aragon.es": "ES24", "jcyl.es": "ES41",
            "cantabria.es": "ES130"}

TIPOS = {"1": "Suministro", "2": "Servicio", "3": "Obra", "21": "Gestión de servicios",
         "31": "Concesión de obra", "40": "Concesión de servicio", "7": "Especial",
         "8": "Privado", "50": "Patrimonial"}
RESULTADOS = {"1": "adjudicada", "2": "adjudicada", "8": "adjudicada", "9": "adjudicada",
              "3": "desierta", "6": "desierta", "7": "desierta", "4": "desistimiento", "5": "renuncia"}

# ---------------------------------------------------------- configuración ---
CONFIG_INICIAL = {
    "provincias": ["ES211", "ES212", "ES213", "ES412", "ES230", "ES130", "ES241", "ES242",
                   "ES243", "ES220", "ES413", "ES414", "ES416", "ES417", "ES419"],
    "palabras": {
        "fuertes": ["audiovisual*", "audio visual", "microfono", "microfonia", "sonido",
                    "megafonia", "pantalla", "proyector", "projector", "videoproyector",
                    "videoproyeccion", "videoconferencia", "videowall", "video wall", "stand",
                    "estand", "totem", "carteleria digital", "ikus entzunezko*",
                    "ikusentzunezko*", "pantaila*", "soinu*", "mikrofono*", "proiektore*",
                    "megafonia*"],
        "normales": ["video", "audio", "audioguia", "monitor", "tele", "television",
                     "televisivo", "evento", "congreso", "conferencia", "ponencia",
                     "concierto", "streaming", "congres", "congressos", "esdeveniment",
                     "concert", "videoservidor", "uhd", "bideo*", "telebista*", "kongresu*", "biltzar*",
                     "jardunaldi*", "ekitaldi*", "kontzertu*", "erakusketa*",
                     "jornadas", "feria", "exposicion", "escenic*", "escenograf*",
                     "dinamizacion", "escenario", "festival", "carpa"],
        "debiles": ["asistencia tecnica", "videovigilancia", "azoka*"],
        "ignorar": ["pantalla acustica", "pantalla antirruido", "pantalla de pilotes",
                    "pantalla de micropilotes", "muro pantalla", "pantalla vegetal",
                    "pantalla facial", "pantalla de proteccion", "monitor deportivo",
                    "monitor de tiempo libre", "monitor de ocio", "monitor de comedor",
                    "monitor de actividades", "monitor de natacion", "monitor socorrista",
                    "monitor de constantes", "monitor de signos", "monitor multiparametrico",
                    "monitor desfibrilador", "monitor fetal", "monitor de hemodialisis",
                    "monitor de transporte", "concierto social", "concierto educativo",
                    "concierto sanitario", "concierto economico", "concierto de plazas",
                    "congreso de los diputados", "palacio de congresos",
                    "aislamiento de sonido", "exposicion a", "exposicion al",
                    "tele radiologia"],
    },
    # Materias por código CPV. "nivel" admite alta, media, baja o no.
    "materias": [
        {"cpv": "323", "nombre": "Equipos de imagen y sonido", "nivel": "alta"},
        {"cpv": "302313", "nombre": "Pantallas y monitores", "nivel": "alta"},
        {"cpv": "3865", "nombre": "Fotografía y proyección", "nivel": "alta"},
        {"cpv": "39154", "nombre": "Stands y material de exposición", "nivel": "alta"},
        {"cpv": "7995", "nombre": "Ferias, congresos y eventos", "nivel": "alta"},
        {"cpv": "5131", "nombre": "Instalación de imagen y sonido", "nivel": "alta"},
        {"cpv": "5034", "nombre": "Mantenimiento audiovisual", "nivel": "alta"},
        {"cpv": "9237", "nombre": "Técnicos de sonido", "nivel": "alta"},
        {"cpv": "32", "nombre": "Equipos de telecomunicaciones", "nivel": "no"},
        {"cpv": "921", "nombre": "Producción de cine y vídeo", "nivel": "media"},
        {"cpv": "922", "nombre": "Servicios de radio y televisión", "nivel": "media"},
        {"cpv": "7993", "nombre": "Diseño especializado", "nivel": "media"},
        {"cpv": "798225", "nombre": "Diseño gráfico", "nivel": "media"},
        {"cpv": "7996", "nombre": "Servicios de fotografía", "nivel": "media"},
        {"cpv": "793414", "nombre": "Campañas de publicidad", "nivel": "media"},
        {"cpv": "80", "nombre": "Educación y formación", "nivel": "baja"},
    ],
    "dias_primera_carga": 30,
    "correo": {"servidor": "smtp.gmail.com", "puerto": 587, "usuario": "", "clave": "",
               "para": []},
}
PUNTOS = {"fuertes": 5, "normales": 3, "debiles": 1, "alta": 5, "media": 3, "baja": 1}

candado_config = threading.Lock()


def leer_config():
    cfg = copy.deepcopy(CONFIG_INICIAL)
    if CONFIG.exists():
        try:
            propia = json.loads(CONFIG.read_text(encoding="utf-8"))
        except ValueError as e:
            raise SystemExit(f"config.json tiene un error de escritura: {e}")
        for k, v in propia.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    else:
        guardar_config(cfg)
    # En la nube, los datos del correo llegan como secretos y no se escriben en ningún fichero.
    for variable, clave in (("CORREO_USUARIO", "usuario"), ("CORREO_CLAVE", "clave"),
                            ("CORREO_PARA", "para"), ("CORREO_SERVIDOR", "servidor")):
        valor = os.environ.get(variable, "").strip()
        if valor:
            cfg["correo"][clave] = re.split(r"[,;\s]+", valor) if clave == "para" else valor
    return cfg


def guardar_config(cfg):
    with candado_config:
        tmp = CONFIG.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(CONFIG)


# ---------------------------------------------------------- clasificación ---
def plano(texto):
    """Minúsculas, sin acentos y con un solo espacio entre palabras."""
    t = unicodedata.normalize("NFD", (texto or "").lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def patron(expresion):
    """'pantalla' acepta plurales; 'audiovisual*' acepta cualquier terminación."""
    trozos = []
    for palabra in expresion.split():
        base = plano(palabra).replace(" ", "")
        if base:
            trozos.append(re.escape(base) + (r"[a-z0-9]*" if palabra.endswith("*") else r"(?:s|es)?"))
    return re.compile(r"\b" + " ".join(trozos) + r"\b") if trozos else None


class Clasificador:
    def __init__(self, cfg):
        pal = cfg["palabras"]
        self.ignorar = [p for p in map(patron, pal["ignorar"]) if p]
        self.palabras = [(w.rstrip("*"), g, p) for g in ("fuertes", "normales", "debiles")
                         for w in pal[g] for p in [patron(w)] if p]
        self.materias = sorted((m for m in cfg["materias"] if m["nivel"] in PUNTOS),
                               key=lambda m: -len(m["cpv"]))

    def __call__(self, texto, cpvs):
        t = plano(texto)
        for p in self.ignorar:
            t = p.sub(" | ", t)
        puntos, motivos, vistos = 0, [], set()
        for nombre, grupo, p in self.palabras:
            m = p.search(t)
            if m and m.group(0) not in vistos:
                vistos.add(m.group(0))
                puntos += PUNTOS[grupo]
                motivos.append(["palabra", m.group(0)])
        materias = {}
        for c in cpvs:
            for m in self.materias:
                if c.startswith(m["cpv"]):
                    materias[m["nombre"]] = PUNTOS[m["nivel"]]
                    break
        if materias:
            puntos += max(materias.values())
            motivos += [["materia", n] for n in materias]
        nivel = "alta" if puntos >= 5 else "media" if puntos >= 3 else "baja" if puntos else None
        return puntos, nivel, motivos


# ------------------------------------------------------- lectura del feed ---
def loc(tag):
    return tag.rsplit("}", 1)[-1]


def hijo(e, *ruta):
    for nombre in ruta:
        if e is None:
            return None
        e = next((c for c in e if loc(c.tag) == nombre), None)
    return e


def hijos(e, nombre):
    return [c for c in e if loc(c.tag) == nombre] if e is not None else []


def txt(e, *ruta):
    e = hijo(e, *ruta) if ruta else e
    return re.sub(r"\s+", " ", e.text).strip() if e is not None and e.text else ""


def numero(t):
    try:
        return float(t)
    except (TypeError, ValueError):
        return None


def fecha_utc(t):
    """Pasa las fechas del feed a UTC en texto, para poder compararlas."""
    if not t:
        return ""
    t = re.sub(r"\.\d+", "", t.strip().replace("Z", "+00:00"))
    try:
        d = datetime.fromisoformat(t)
    except ValueError:
        return ""
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def enlace(u):
    return u if u and u.lower().startswith(("http://", "https://")) else ""


def lugares(status, proyecto, url):
    """Provincias donde se ejecuta y provincia del organismo que contrata."""
    codigos = []
    for p in [proyecto] + [hijo(l, "ProcurementProject") for l in hijos(status, "ProcurementProjectLot")]:
        for r in hijos(p, "RealizedLocation"):
            c = txt(r, "CountrySubentityCode")
            if c and c not in codigos:
                codigos.append(c)
    parte = hijo(status, "LocatedContractingParty")
    postal = POSTALES.get(txt(parte, "Party", "PostalAddress", "PostalZone")[:2])
    ejecucion, zona = [], []
    for c in codigos:
        c = UNICAS.get(c, c)
        if c in PROVINCIAS:
            ejecucion.append(c)
        elif c in REGIONES:
            ejecucion.append(postal if postal and postal.startswith(c) else c)
    zona += ejecucion
    if not ejecucion:
        origen = postal
        if not origen:
            servidor = urlparse(url).netloc.lower()
            origen = next((p for d, p in PORTALES.items()
                           if servidor == d or servidor.endswith("." + d)), None)
        if origen:
            zona.append(origen)
    return list(dict.fromkeys(zona)), codigos, bool(zona and codigos and not ejecucion)


def leer_entrada(e, fuente):
    status = hijo(e, "ContractFolderStatus")
    if status is None:
        return None
    url = enlace((hijo(e, "link").get("href") if hijo(e, "link") is not None else "") or "")
    proyecto = hijo(status, "ProcurementProject")
    zona, nuts, fuera = lugares(status, proyecto, url)
    if not zona:
        return None

    titulo = txt(proyecto, "Name") or txt(e, "title")
    lotes, cpvs = [], []
    for l in hijos(status, "ProcurementProjectLot"):
        p = hijo(l, "ProcurementProject")
        lotes.append({"n": txt(l, "ID"), "nombre": txt(p, "Name"),
                      "importe": numero(txt(p, "BudgetAmount", "TaxExclusiveAmount"))})
    for p in [proyecto] + [hijo(l, "ProcurementProject") for l in hijos(status, "ProcurementProjectLot")]:
        for r in hijos(p, "RequiredCommodityClassification"):
            c = re.sub(r"\D", "", txt(r, "ItemClassificationCode"))[:8]
            if c and c not in cpvs:
                cpvs.append(c)

    parte = hijo(status, "LocatedContractingParty")
    organo = txt(parte, "Party", "PartyName", "Name")
    padre = txt(parte, "ParentLocatedParty", "PartyName", "Name")
    plazo = hijo(status, "TenderingProcess", "TenderSubmissionDeadlinePeriod")
    limite = txt(plazo, "EndDate")[:10]
    if limite:
        limite += "T" + (txt(plazo, "EndTime")[:5] or "23:59")

    fechas = [(txt(v, "NoticeTypeCode") != "DOC_CN", txt(d, "IssueDate")[:10])
              for v in hijos(status, "ValidNoticeInfo")
              for s in hijos(v, "AdditionalPublicationStatus")
              for d in hijos(s, "AdditionalPublicationDocumentReference")]
    documentos = []
    for tag, nombre in (("LegalDocumentReference", "Pliego administrativo"),
                        ("TechnicalDocumentReference", "Pliego técnico")):
        for d in hijos(status, tag):
            u = enlace(txt(d, "Attachment", "ExternalReference", "URI"))
            if u:
                documentos.append({"nombre": nombre, "url": u})
    ganadores, resultados = [], []
    for r in hijos(status, "TenderResult"):
        importe = numero(txt(r, "AwardedTenderedProject", "LegalMonetaryTotal", "TaxExclusiveAmount"))
        nombres = []
        for w in hijos(r, "WinningParty"):
            n = txt(w, "PartyName", "Name")
            if n and n not in nombres:
                nombres.append(n)
            if n and not any(g["nombre"] == n and g["importe"] == importe for g in ganadores):
                ganadores.append({"nombre": n, "importe": importe})
        cuantas = numero(txt(r, "ReceivedTenderQuantity"))
        resultados.append({
            "lote": txt(r, "AwardedTenderedProject", "ProcurementProjectLotID"),
            "tipo": RESULTADOS.get(txt(r, "ResultCode"), ""), "fecha": txt(r, "AwardDate")[:10],
            "empresas": int(cuantas) if cuantas is not None else None, "ganadores": nombres,
            "importe": importe, "menor": numero(txt(r, "LowerTenderAmount")) or None,
            "mayor": numero(txt(r, "HigherTenderAmount")) or None})
    avisos = [txt(d, "IssueDate")[:10]
              for v in hijos(status, "ValidNoticeInfo")
              if txt(v, "NoticeTypeCode") in ("DOC_CAN_ADJ", "DOC_FORM")
              for s in hijos(v, "AdditionalPublicationStatus")
              for d in hijos(s, "AdditionalPublicationDocumentReference")]
    resuelto = max([r["fecha"] for r in resultados], default="") or min(filter(None, avisos), default="")

    presupuesto = hijo(proyecto, "BudgetAmount")
    valor = numero(txt(presupuesto, "EstimatedOverallContractAmount"))
    return {
        "id": txt(e, "id"), "actualizado": fecha_utc(txt(e, "updated")), "fuente": fuente,
        "estado": txt(status, "ContractFolderStatusCode"),
        "expediente": txt(status, "ContractFolderID"), "titulo": titulo, "organo": organo,
        "padre": padre if padre != organo else "", "url": url,
        "tipo": TIPOS.get(txt(proyecto, "TypeCode"), ""), "cpv": cpvs, "zona": zona,
        "nuts": nuts, "fuera": int(fuera),
        "importe": numero(txt(presupuesto, "TaxExclusiveAmount")) or valor, "valor": valor,
        "publicado": min([f for f in fechas if f[1]], default=("", ""))[1], "limite": limite,
        "lotes": lotes, "documentos": documentos, "ganadores": ganadores,
        "resultados": resultados, "resuelto": resuelto if resultados else "",
    }


class NoEsFeed(Exception):
    pass


def leer_pagina(datos, fuente):
    """Devuelve (entradas de la zona, bajas, siguiente, más reciente, más antigua, total)."""
    entradas, bajas, siguiente, fechas, total = [], [], None, [], 0
    raiz = None
    try:
        for evento, e in ET.iterparse(io.BytesIO(datos), events=("start", "end")):
            if evento == "start":
                if raiz is None:
                    raiz = e
                    if loc(e.tag) != "feed":
                        raise NoEsFeed("la web ha respondido con otra página")
                continue
            nombre = loc(e.tag)
            if nombre == "entry":
                total += 1
                f = fecha_utc(txt(e, "updated"))
                if f:
                    fechas.append(f)
                x = leer_entrada(e, fuente)
                if x and x["id"]:
                    entradas.append(x)
                raiz.remove(e)
            elif nombre == "deleted-entry":
                bajas.append((e.get("ref"), fecha_utc(e.get("when"))))
            elif nombre == "link" and e.get("rel") == "next":
                siguiente = e.get("href")
    except ET.ParseError as err:
        raise NoEsFeed(f"el fichero ha llegado incompleto ({err})")
    return entradas, bajas, siguiente, max(fechas, default=""), min(fechas, default=""), total


# ----------------------------------------------------------- base de datos ---
JSONES = ("cpv", "zona", "nuts", "lotes", "documentos", "ganadores", "resultados", "motivos")
LECTURA = 2  # sube cuando se guardan datos nuevos de cada anuncio, para volver a leer los recientes
CAMPOS = ("id", "actualizado", "fuente", "estado", "expediente", "titulo", "organo", "padre",
          "url", "tipo", "cpv", "zona", "nuts", "fuera", "importe", "valor", "publicado",
          "limite", "lotes", "documentos", "ganadores", "resultados", "resuelto")


def abrir():
    db = sqlite3.connect(BASE, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS licitaciones(
      id TEXT PRIMARY KEY, actualizado TEXT, fuente TEXT, estado TEXT, expediente TEXT,
      titulo TEXT, organo TEXT, padre TEXT, url TEXT, tipo TEXT, cpv TEXT, zona TEXT, nuts TEXT,
      fuera INTEGER, importe REAL, valor REAL, publicado TEXT, limite TEXT, lotes TEXT,
      documentos TEXT, ganadores TEXT, puntos INTEGER, nivel TEXT, motivos TEXT, visto TEXT,
      cambio TEXT DEFAULT '', marca TEXT DEFAULT '', nota TEXT DEFAULT '',
      avisada INTEGER DEFAULT 0);
    CREATE INDEX IF NOT EXISTS por_nivel ON licitaciones(nivel, limite);
    CREATE TABLE IF NOT EXISTS bajas(id TEXT PRIMARY KEY, cuando TEXT);
    CREATE TABLE IF NOT EXISTS tramos(
      n INTEGER PRIMARY KEY AUTOINCREMENT, fuente TEXT, url TEXT, hasta TEXT);
    CREATE TABLE IF NOT EXISTS ajustes(clave TEXT PRIMARY KEY, valor TEXT);
    """)
    ampliar(db)
    return db


def ampliar(db):
    """Añade las columnas nuevas a una base ya creada y deja apuntada la relectura de lo reciente.

    La relectura es un tramo más: se hace a ratos, después de las novedades de cada día."""
    if "lectura" in {c["name"] for c in db.execute("PRAGMA table_info(licitaciones)")}:
        return
    with db:
        db.execute("ALTER TABLE licitaciones ADD COLUMN resultados TEXT DEFAULT '[]'")
        db.execute("ALTER TABLE licitaciones ADD COLUMN resuelto TEXT DEFAULT ''")
        db.execute("ALTER TABLE licitaciones ADD COLUMN lectura INTEGER DEFAULT 1")
        db.execute("ALTER TABLE tramos ADD COLUMN relectura INTEGER DEFAULT 0")
        hasta = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%S")
        for fuente, (_, ruta) in FUENTES.items():
            if db.execute("SELECT 1 FROM licitaciones WHERE fuente=? LIMIT 1", (fuente,)).fetchone():
                db.execute("INSERT INTO tramos(fuente,url,hasta,relectura) VALUES(?,?,?,1)",
                           (fuente, SERVIDORES[0] + ruta, hasta))


def ajuste(db, clave, valor=None):
    if valor is None:
        f = db.execute("SELECT valor FROM ajustes WHERE clave=?", (clave,)).fetchone()
        return f[0] if f else ""
    db.execute("INSERT INTO ajustes VALUES(?,?) ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor",
               (clave, valor))


def texto_de(x):
    return " | ".join([x["titulo"]] + [l["nombre"] for l in x["lotes"] if l["nombre"]])


def dia(limite):
    return f"{limite[8:10]}/{limite[5:7]} {limite[11:16]}" if limite else "sin fecha"


def guardar_pagina(db, entradas, bajas, clasificar, ahora):
    nuevas = 0
    for ref, cuando in bajas:
        db.execute("INSERT INTO bajas VALUES(?,?) ON CONFLICT(id) DO UPDATE SET "
                   "cuando=max(cuando, excluded.cuando)", (ref, cuando))
    for x in entradas:
        previa = db.execute("SELECT actualizado, limite, estado, cambio, lectura FROM licitaciones WHERE id=?",
                            (x["id"],)).fetchone()
        # El feed va de lo más nuevo a lo más viejo: una versión anterior no pisa a la actual.
        if previa and (previa["actualizado"], previa["lectura"]) >= (x["actualizado"], LECTURA):
            continue
        puntos, nivel, motivos = clasificar(texto_de(x), x["cpv"])
        cambio = previa["cambio"] if previa else ""
        if previa and x["limite"] and previa["limite"] and x["limite"] != previa["limite"]:
            cambio = f"El plazo ha cambiado: antes {dia(previa['limite'])}, ahora {dia(x['limite'])}"
        fila = {k: json.dumps(x[k], ensure_ascii=False) if k in JSONES else x[k] for k in CAMPOS}
        fila.update(puntos=puntos, nivel=nivel, cambio=cambio, visto=ahora, lectura=LECTURA,
                    motivos=json.dumps(motivos, ensure_ascii=False))
        cols = list(fila)
        db.execute(
            f"INSERT INTO licitaciones({','.join(cols)}) VALUES({','.join(':' + c for c in cols)}) "
            "ON CONFLICT(id) DO UPDATE SET "
            + ",".join(f"{c}=excluded.{c}" for c in cols if c not in ("id", "visto")), fila)
        if not previa and nivel in ("alta", "media"):
            nuevas += 1
    return nuevas


def reclasificar(db, cfg):
    clasificar = Clasificador(cfg)
    with db:
        for f in db.execute("SELECT id, titulo, lotes, cpv FROM licitaciones").fetchall():
            x = {"titulo": f["titulo"], "lotes": json.loads(f["lotes"])}
            puntos, nivel, motivos = clasificar(texto_de(x), json.loads(f["cpv"]))
            db.execute("UPDATE licitaciones SET puntos=?, nivel=?, motivos=? WHERE id=?",
                       (puntos, nivel, json.dumps(motivos, ensure_ascii=False), f["id"]))


# --------------------------------------------------------------- descarga ---
def con_curl(url):
    """Respaldo para equipos donde Python no encuentra los certificados del sistema."""
    if not shutil.which("curl"):
        raise OSError("Python no reconoce el certificado de la web y este equipo no tiene curl. "
                      "En Mac, abre «Install Certificates.command» en la carpeta de Python.")
    r = subprocess.run(["curl", "-sSfL", "--compressed", "--max-time", "240", "-A", AGENTE, url],
                       capture_output=True)
    if r.returncode:
        raise OSError(r.stderr.decode("utf-8", "replace").strip() or "curl no ha podido descargar")
    return r.stdout


def descargar(url):
    pet = urllib.request.Request(url, headers={"User-Agent": AGENTE, "Accept-Encoding": "gzip",
                                               "Accept": "application/atom+xml, application/xml, */*"})
    try:
        with urllib.request.urlopen(pet, timeout=120) as r:
            datos = r.read()
            return gzip.decompress(datos) if r.headers.get("Content-Encoding") == "gzip" else datos
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLCertVerificationError):
            return con_curl(url)
        raise


def pagina(url, fuente, esperas=(2, 6, 15)):
    for i in range(len(esperas) + 1):
        try:
            return leer_pagina(descargar(url), fuente)
        except (OSError, EOFError, NoEsFeed) as e:
            fatal = isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 404, 410)
            if fatal or i == len(esperas):
                raise
            time.sleep(esperas[i])


def portada(ruta, fuente):
    error = None
    for servidor in SERVIDORES:
        try:
            return servidor + ruta, pagina(servidor + ruta, fuente)
        except (OSError, EOFError, NoEsFeed) as e:
            error = error or e
    raise error


def explicar(e):
    if isinstance(e, urllib.error.HTTPError):
        return f"la web ha respondido con el error {e.code}"
    if isinstance(e, urllib.error.URLError) and isinstance(e.reason, (socket.gaierror, ConnectionError)):
        return "no hay conexión con la web"
    if isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError):
        return "la web no ha respondido a tiempo"
    return str(getattr(e, "reason", None) or e)


class Progreso:
    def __init__(self):
        self.candado = threading.Lock()
        self.datos = {"activo": False, "texto": "", "paginas": 0, "leidas": 0, "nuevas": 0,
                      "avance": 0, "errores": [], "fin": ""}

    def poner(self, **k):
        with self.candado:
            self.datos.update(k)

    def ver(self):
        with self.candado:
            return copy.deepcopy(self.datos)


progreso = Progreso()
candado_actualizar = threading.Lock()


def actualizar(dias=None, avisar=None, minutos=None):
    """Recorre los dos feeds hasta donde se quedó la última vez.

    Cada tramo pendiente se guarda en la base, así que si se corta la conexión
    la siguiente ejecución sigue por la misma página. Con "minutos" para al llegar
    a ese tiempo y deja el resto para la próxima vez."""
    fin = time.monotonic() + minutos * 60 if minutos else None
    if not candado_actualizar.acquire(blocking=False):
        return None
    try:
        cfg = leer_config()
        clasificar = Clasificador(cfg)
        avisar = avisar or (lambda t: None)
        ahora = datetime.now(timezone.utc)
        sello = ahora.strftime("%Y-%m-%dT%H:%M:%S")
        tot = {"paginas": 0, "leidas": 0, "nuevas": 0}
        errores = []
        progreso.poner(activo=True, texto="Conectando", avance=0, errores=[], fin="", **tot)

        with closing(abrir()) as db:
            # Primero lo nuevo de las dos fuentes; si queda tiempo, la relectura de lo ya guardado.
            pasos = [(f, 0) for f in FUENTES] + [
                (f, 1) for f in FUENTES
                if db.execute("SELECT 1 FROM tramos WHERE fuente=? AND relectura=1", (f,)).fetchone()]
            for i, (fuente, relectura) in enumerate(pasos):
                nombre, ruta = FUENTES[fuente]
                tope = ajuste(db, "tope_" + fuente)
                hasta = tope
                if dias or not tope:
                    margen = timedelta(days=dias or cfg["dias_primera_carga"])
                    hasta = (ahora - margen).strftime("%Y-%m-%dT%H:%M:%S")

                def anotar(p, inicio):
                    entradas, bajas, _, _, vieja, total = p
                    tot["nuevas"] += guardar_pagina(db, entradas, bajas, clasificar, sello)
                    tot["paginas"] += 1
                    tot["leidas"] += total
                    if vieja:
                        ajuste(db, ("releido_" if relectura else "leido_") + fuente, vieja)
                    trecho = _segundos(sello, inicio) or 1
                    parte = min(1, max(0, _segundos(sello, vieja or sello) / trecho))
                    verbo = "releído" if relectura else "leído"
                    t = f"{nombre}: {verbo} hasta el {vieja[8:10]}/{vieja[5:7]}" if vieja else nombre
                    progreso.poner(texto=t, avance=(i + parte) / len(pasos), **tot)
                    avisar(f"{t} ({tot['leidas']} anuncios, {tot['nuevas']} nuevas para ti)")

                try:
                    progreso.poner(texto=nombre, avance=i / len(pasos))
                    if not relectura:
                        url, p = portada(ruta, fuente)
                        with db:
                            anotar(p, hasta)
                            if p[2] and p[4] > hasta:
                                db.execute("INSERT INTO tramos(fuente,url,hasta) VALUES(?,?,?)",
                                           (fuente, urljoin(url, p[2]), hasta))
                            if p[3] > tope:
                                ajuste(db, "tope_" + fuente, p[3])
                    while True:
                        t = db.execute("SELECT * FROM tramos WHERE fuente=? AND relectura=? ORDER BY n DESC LIMIT 1",
                                       (fuente, relectura)).fetchone()
                        if not t:
                            break
                        if fin and time.monotonic() > fin:
                            avisar(f"{nombre}: se acaba el tiempo, el resto queda para la próxima búsqueda")
                            break
                        time.sleep(0.3)
                        p = pagina(t["url"], fuente)
                        with db:
                            anotar(p, t["hasta"])
                            sig = urljoin(t["url"], p[2]) if p[2] else None
                            if sig and sig != t["url"] and (not p[4] or p[4] > t["hasta"]):
                                db.execute("UPDATE tramos SET url=? WHERE n=?", (sig, t["n"]))
                            else:
                                db.execute("DELETE FROM tramos WHERE n=?", (t["n"],))
                except (OSError, EOFError, NoEsFeed) as e:
                    motivo = explicar(e)
                    if not relectura:
                        errores.append(f"{nombre}: {motivo}")
                    avisar(f"{nombre}: no se ha podido completar ({motivo})")
            with db:
                if len(errores) < len(FUENTES):
                    ajuste(db, "ultima", sello)
                    if not ajuste(db, "primera"):
                        ajuste(db, "primera", sello)
        progreso.poner(errores=errores, avance=1, **tot)
        return {**tot, "errores": errores}
    finally:
        progreso.poner(activo=False, fin=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"))
        candado_actualizar.release()


def _segundos(a, b):
    f = "%Y-%m-%dT%H:%M:%S"
    return (datetime.strptime(a, f) - datetime.strptime(b, f)).total_seconds()


def importar(fichero):
    """Carga a mano un .zip mensual o un .atom descargado de la web de Hacienda."""
    ruta = Path(fichero)
    clasificar = Clasificador(leer_config())
    sello = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")

    def ficheros():
        if ruta.suffix.lower() == ".zip":
            with zipfile.ZipFile(ruta) as z:
                for n in z.namelist():
                    if n.lower().endswith(".atom"):
                        yield n, z.read(n)
        else:
            yield ruta.name, ruta.read_bytes()

    leidas = nuevas = 0
    with closing(abrir()) as db:
        for nombre, datos in ficheros():
            fuente = "agregadas" if "agregadas" in nombre.lower() else "estado"
            entradas, bajas, _, _, _, total = leer_pagina(datos, fuente)
            with db:
                nuevas += guardar_pagina(db, entradas, bajas, clasificar, sello)
            leidas += total
            print(f"  {nombre}: {total} anuncios")
    print(f"Leídos {leidas} anuncios, {nuevas} nuevas para ti.")


# --------------------------------------------------------------- consulta ---
GOBIERNOS = ("Gobierno Vasco", "Gobierno de Navarra", "Gobierno de La Rioja", "Gobierno de Aragón",
             "Gobierno de Cantabria", "Junta de Castilla y León")
COMUNIDADES = {"comunidad de la rioja": "Gobierno de La Rioja",
               "comunidad autonoma de la rioja": "Gobierno de La Rioja",
               "comunidad autonoma de cantabria": "Gobierno de Cantabria",
               "comunidad autonoma de aragon": "Gobierno de Aragón",
               "diputacion general de aragon": "Gobierno de Aragón"}
DEPARTAMENTO = re.compile(r"^(vice)?consejer|^departamento|^direccion general|^secretaria|^subdireccion|"
                          r"^el director|^la directora|^servicio de |^direccion de ")
ENTIDAD = re.compile(r"\b(?:del|de la|de los|de las|de)\s+((?:Ayuntamiento|Diputaci[oó]n|Comarca|Mancomunidad|"
                     r"Universidad|Consorcio|Concejo|Junta Vecinal|Entidad Local|Parlamento)\b.+)$", re.I)


def legible(nombre):
    """AYUNTAMIENTO DE LEÓN -> Ayuntamiento de León."""
    if len(nombre) < 12 or nombre != nombre.upper():
        return nombre
    menores = {"de", "del", "la", "las", "los", "el", "y", "e", "en"}
    return " ".join(p if i and p in menores
                    else p.upper() if re.fullmatch(r"(\w\.)+,?|s[alm]u?[.,]?", p) else p[:1].upper() + p[1:]
                    for i, p in enumerate(nombre.lower().split()))


def convocante(organo, padre, url):
    """Quién convoca, en corto: el ayuntamiento, la diputación, el gobierno o el ente público.

    Los datos oficiales dan el órgano que firma («Alcaldía del Ayuntamiento de...») y, a
    veces, la entidad a la que pertenece, cada portal a su manera."""
    o, p = plano(organo), plano(padre)
    servidor = urlparse(url).netloc.lower()
    if p in COMUNIDADES:
        return COMUNIDADES[p] if DEPARTAMENTO.search(o) or not organo else legible(organo)
    if DEPARTAMENTO.search(o) or DEPARTAMENTO.search(p):
        for g in GOBIERNOS:
            if plano(g) == p or o.endswith(" " + plano(g)):
                return g
        if DEPARTAMENTO.search(p) and servidor.endswith("navarra.es"):
            return "Gobierno de Navarra"
        if not padre and servidor.endswith("jcyl.es"):
            return "Junta de Castilla y León"
    if p and o.startswith(p) and o != p:
        return legible(padre)
    m = ENTIDAD.search(organo)
    if m and not re.match(r"(?i)(servicios|sociedad|empresa|fundaci|patronato|instituto)", organo):
        return legible(padre if plano(m.group(1)) in p else m.group(1))
    return legible(padre or organo)


def fase(f, ahora, hoy):
    e = f["estado"]
    if e == "PRE":
        return "previa"
    if e == "PUB":
        if f["limite"]:
            return "abierta" if f["limite"] >= ahora else "cerrada"
        reciente = f["publicado"] >= (hoy - timedelta(days=45)).strftime("%Y-%m-%d")
        return "abierta" if reciente else "cerrada"
    if e in ("ADJ", "RES"):
        return "adjudicada" if json.loads(f["ganadores"]) else "desierta"
    return "anulada" if e == "ANUL" else "cerrada"


def en_zona(zona, elegidas):
    return any(z in elegidas or (z in REGIONES and any(p.startswith(z) for p in elegidas)) for z in zona)


def listado(db, cfg, momento=None):
    hoy = momento or datetime.now()
    ahora = hoy.strftime("%Y-%m-%dT%H:%M")
    corte = (hoy - timedelta(days=400)).strftime("%Y-%m-%dT%H:%M:%S")
    elegidas = set(cfg["provincias"])
    salida = []
    for f in db.execute(
            "SELECT l.* FROM licitaciones l LEFT JOIN bajas b ON b.id=l.id AND b.cuando>=l.actualizado "
            "WHERE (l.nivel IS NOT NULL AND b.id IS NULL AND l.actualizado>=?) OR l.marca='guardada' "
            "OR l.nota<>''", (corte,)):
        zona = json.loads(f["zona"])
        if not f["marca"] and not f["nota"] and not en_zona(zona, elegidas):
            continue
        x = {k: json.loads(f[k]) if k in JSONES else f[k] for k in f.keys() if k not in ("fuente", "lectura")}
        x["fase"] = fase(f, ahora, hoy)
        if not x["resultados"]:  # leídas antes de guardar el detalle de la resolución
            x["resultados"] = [{"lote": "", "tipo": "adjudicada", "fecha": "", "empresas": None,
                                "ganadores": [g["nombre"]], "importe": g["importe"],
                                "menor": None, "mayor": None} for g in x["ganadores"]]
        x["convoca"] = convocante(f["organo"] or "", f["padre"] or "", f["url"] or "")
        salida.append(x)
    return salida


# ----------------------------------------------------------------- correo ---
def euros(n):
    return f"{n:,.0f} €".replace(",", ".") if n else "Importe sin publicar"


def nombres_zona(zona):
    return ", ".join(PROVINCIAS.get(z) or REGIONES.get(z, z) for z in zona)


def enviar_correo(cfg, db):
    c = cfg["correo"]
    if not (c["usuario"] and c["clave"] and c["para"]):
        print("Correo sin configurar: faltan usuario, clave o para.")
        return False
    filas = [x for x in listado(db, cfg)
             if x["nivel"] in ("alta", "media") and x["fase"] in ("abierta", "previa")
             and not x["avisada"] and x["marca"] != "descartada"]
    if not filas:
        print("No hay licitaciones nuevas que enviar.")
        return True
    filas.sort(key=lambda x: (x["nivel"] != "alta", x["limite"] or "9999"))
    e = html.escape
    bloques, planas = [], []
    for x in filas:
        publicada = f"{x['publicado'][8:10]}/{x['publicado'][5:7]}" if x["publicado"] else "sin dato"
        datos = (f"Publicada: {publicada}. Fecha límite: {dia(x['limite'])}. "
                 f"{nombres_zona(x['zona'])}. {euros(x['importe'])}.")
        por = ", ".join(m[1] for m in x["motivos"])
        bloques.append(
            f'<tr><td style="padding:14px 0;border-bottom:1px solid #d5dbe1">'
            f'<a href="{e(x["url"], True)}" style="font-weight:600;color:#0b3a6f">{e(x["titulo"])}</a>'
            f'<br>Convoca: {e(x["convoca"])}<br>{e(datos)}'
            f'<br><span style="color:#5b6875">Relevancia {x["nivel"]}: {e(por)}</span></td></tr>')
        planas.append(f"{x['titulo']}\nConvoca: {x['convoca']}\n{datos}\n{x['url']}\n")
    una = len(filas) == 1
    m = EmailMessage()
    m["Subject"] = "1 licitación nueva" if una else f"{len(filas)} licitaciones nuevas"
    m["From"], m["To"] = c["usuario"], ", ".join(c["para"])
    panel = enlace(os.environ.get("PANEL_URL", ""))
    if panel:
        planas.append(f"Ver el panel: {panel}")
        bloques.append(f'<tr><td style="padding:16px 0"><a href="{e(panel, True)}">Ver el panel</a></td></tr>')
    m.set_content("\n".join(planas))
    m.add_alternative('<div style="font:15px/1.5 Arial,sans-serif;max-width:680px"><table width="100%" '
                      f'cellspacing="0">{"".join(bloques)}</table></div>', subtype="html")
    puerto = int(c["puerto"])
    if puerto == 465:
        s = smtplib.SMTP_SSL(c["servidor"], puerto, timeout=40, context=ssl.create_default_context())
    else:
        s = smtplib.SMTP(c["servidor"], puerto, timeout=40)
    with s:
        if puerto != 465:
            s.starttls(context=ssl.create_default_context())
        s.login(c["usuario"], c["clave"])
        s.send_message(m)
    with db:
        db.executemany("UPDATE licitaciones SET avisada=1 WHERE id=?", [(x["id"],) for x in filas])
    print(f"Enviado a {m['To']}: {m['Subject']}.")
    return True


# ------------------------------------------------------------------ panel ---
def config_publica(cfg):
    return {k: cfg[k] for k in ("provincias", "palabras", "materias")}


def datos_panel(db, cfg):
    return contactos.anadir({"licitaciones": listado(db, cfg), "config": config_publica(cfg),
            "nombres": {**PROVINCIAS, **REGIONES}, "todas": list(PROVINCIAS),
            "ultima": ajuste(db, "ultima"), "primera": ajuste(db, "primera"),
            "fuentes": [{"nombre": n, "hasta": ajuste(db, "tope_" + f),
                         **{clave: ajuste(db, a + f) if db.execute(
                             "SELECT 1 FROM tramos WHERE fuente=? AND relectura=?", (f, r)).fetchone() else ""
                            for clave, a, r in (("falta", "leido_", 0), ("relee", "releido_", 1))}}
                        for f, (n, _) in FUENTES.items()]})


def buscar_contactos(minutos):
    """Contacto de las empresas que ganan algo de lo tuyo."""
    cfg = leer_config()
    with closing(abrir()) as db:
        resueltas = [x for x in listado(db, cfg) if x["fase"] == "adjudicada"
                     and (x["nivel"] in ("alta", "media") or x["marca"] == "guardada")]
    return contactos.actualizar(resueltas, minutos)


def publicar(carpeta):
    """Panel de solo lectura para colgar en una web. Las marcas y notas se quedan en cada navegador."""
    destino = Path(carpeta)
    destino.mkdir(parents=True, exist_ok=True)
    cfg = leer_config()
    with closing(abrir()) as db:
        reclasificar(db, cfg)
        datos = datos_panel(db, cfg)
    for x in datos["licitaciones"]:
        x["marca"] = x["nota"] = ""
        del x["avisada"]
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    web = f"https://github.com/{repo}" if re.fullmatch(r"[\w.-]+/[\w.-]+", repo) else ""
    pagina_web = PANEL.read_text(encoding="utf-8").replace('<html lang="es">', f'<html lang="es" data-web="{web}">', 1)
    (destino / "index.html").write_text(pagina_web, encoding="utf-8")
    (destino / "datos.json").write_text(json.dumps(datos, ensure_ascii=False, separators=(",", ":")),
                                        encoding="utf-8")
    abiertas = sum(x["fase"] == "abierta" and x["nivel"] != "baja" for x in datos["licitaciones"])
    print(f"Panel creado en {destino}: {abiertas} abiertas que encajan.")


def validar_config(d):
    provincias = [p for p in d["provincias"] if p in PROVINCIAS]
    if not provincias:
        raise ValueError("Elige al menos una provincia")
    palabras = {}
    for g in ("fuertes", "normales", "debiles", "ignorar"):
        limpias = [re.sub(r"\s+", " ", str(p)).strip()[:80] for p in d["palabras"][g]]
        palabras[g] = list(dict.fromkeys(p for p in limpias if patron(p)))
    materias = []
    for m in d["materias"]:
        cpv = re.sub(r"\D", "", str(m["cpv"]))[:8]
        if len(cpv) >= 2 and m["nivel"] in ("alta", "media", "baja", "no"):
            materias.append({"cpv": cpv, "nombre": str(m["nombre"])[:80] or cpv, "nivel": m["nivel"]})
    return {"provincias": provincias, "palabras": palabras, "materias": materias}


class Panel(BaseHTTPRequestHandler):
    server_version = "Licitaciones"

    def log_message(self, *a):
        pass

    def responder(self, codigo, cuerpo, tipo="application/json; charset=utf-8"):
        if not isinstance(cuerpo, bytes):
            cuerpo = json.dumps(cuerpo, ensure_ascii=False).encode()
        comprimir = len(cuerpo) > 2000 and "gzip" in self.headers.get("Accept-Encoding", "")
        if comprimir:
            cuerpo = gzip.compress(cuerpo, 5)
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if comprimir:
            self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        self.wfile.write(cuerpo)

    def permitido(self):
        # Solo este equipo, y solo la propia página del panel.
        if self.headers.get("Host", "").rsplit(":", 1)[0] not in ("127.0.0.1", "localhost"):
            self.responder(403, {"error": "Acceso no permitido"})
            return False
        if self.command == "POST" and self.headers.get("X-Panel") != "1":
            self.responder(403, {"error": "Acceso no permitido"})
            return False
        return True

    def do_GET(self):
        if not self.permitido():
            return
        ruta = urlparse(self.path).path
        if ruta == "/":
            self.responder(200, PANEL.read_bytes(), "text/html; charset=utf-8")
        elif ruta == "/api/progreso":
            self.responder(200, progreso.ver())
        elif ruta == "/api/datos":
            cfg = leer_config()
            with closing(abrir()) as db:
                self.responder(200, datos_panel(db, cfg))
        else:
            self.responder(404, {"error": "No existe"})

    def do_POST(self):
        if not self.permitido():
            return
        try:
            largo = int(self.headers.get("Content-Length", 0))
            if largo > 1_000_000:
                raise ValueError("Demasiados datos")
            d = json.loads(self.rfile.read(largo) or b"{}")
            ruta = urlparse(self.path).path
            if ruta == "/api/actualizar":
                lanzar_actualizacion()
                self.responder(200, {"ok": True})
            elif ruta == "/api/marca":
                if d["marca"] not in ("", "guardada", "descartada"):
                    raise ValueError("Marca desconocida")
                with closing(abrir()) as db, db:
                    db.execute("UPDATE licitaciones SET marca=?, nota=? WHERE id=?",
                               (d["marca"], str(d.get("nota", ""))[:4000], d["id"]))
                self.responder(200, {"ok": True})
            elif ruta == "/api/config":
                cfg = leer_config()
                cfg.update(validar_config(d))
                guardar_config(cfg)
                with closing(abrir()) as db:
                    reclasificar(db, cfg)
                self.responder(200, {"ok": True})
            else:
                self.responder(404, {"error": "No existe"})
        except (ValueError, KeyError, TypeError) as e:
            self.responder(400, {"error": str(e)})


def lanzar_actualizacion():
    if not progreso.ver()["activo"]:
        progreso.poner(activo=True, texto="Conectando", avance=0)
        threading.Thread(target=_actualizar_seguro, daemon=True).start()


def _actualizar_seguro():
    try:
        actualizar()
    except Exception as e:  # que un fallo inesperado se vea en el panel
        progreso.poner(activo=False, errores=[f"Error inesperado: {e}"])


def abrir_panel(navegador=True):
    servidor = None
    for puerto in range(PUERTO, PUERTO + 10):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{puerto}/api/progreso", timeout=1) as r:
                if r.headers.get("Server", "").startswith("Licitaciones"):
                    print("El panel ya estaba abierto.")
                    if navegador:
                        webbrowser.open(f"http://127.0.0.1:{puerto}/")
                    return
            continue
        except OSError:
            pass
        try:
            servidor = ThreadingHTTPServer(("127.0.0.1", puerto), Panel)
            break
        except OSError:
            continue
    if servidor is None:
        raise SystemExit("No hay ningún puerto libre para abrir el panel.")
    cfg = leer_config()
    with closing(abrir()) as db:
        reclasificar(db, cfg)
        ultima = ajuste(db, "ultima")
    ahora = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    if not ultima or _segundos(ahora, ultima) > 8 * 3600:
        lanzar_actualizacion()
    url = f"http://127.0.0.1:{servidor.server_address[1]}/"
    print(f"Panel abierto en {url}\nDeja esta ventana abierta mientras lo uses. Ctrl+C para cerrar.")
    if navegador:
        webbrowser.open(url)
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrado.")


def programar():
    aqui, py = Path(__file__).resolve(), sys.executable
    print("Para que busque solo cada mañana a las 8:00, pega esto en una terminal:\n")
    if sys.platform == "win32":
        print(f'schtasks /Create /TN "Licitaciones" /SC DAILY /ST 08:00 '
              f'/TR "\\"{py}\\" \\"{aqui}\\" actualizar --correo"')
        print("\nPara quitarlo:  schtasks /Delete /TN \"Licitaciones\"")
    else:
        print(f'(crontab -l 2>/dev/null; echo \'0 8 * * * "{py}" "{aqui}" actualizar --correo\') | crontab -')
        print("\nPara quitarlo, borra esa línea con:  crontab -e")
    print("\nEl equipo tiene que estar encendido a esa hora.")


def main():
    for s in (sys.stdout, sys.stderr):
        if s and hasattr(s, "reconfigure"):
            s.reconfigure(errors="replace")
    a = argparse.ArgumentParser(description="Rastreador de licitaciones")
    sub = a.add_subparsers(dest="orden")
    p = sub.add_parser("panel", help="abre el panel (es lo que hace por defecto)")
    p.add_argument("--sin-navegador", action="store_true")
    p = sub.add_parser("actualizar", help="busca novedades sin abrir el panel")
    p.add_argument("--dias", type=int, help="vuelve a leer los últimos N días")
    p.add_argument("--minutos", type=float, help="para al cabo de N minutos y sigue la próxima vez")
    p.add_argument("--correo", action="store_true", help="envía las nuevas por correo")
    p = sub.add_parser("importar", help="carga un .zip o .atom descargado a mano")
    p.add_argument("fichero")
    p = sub.add_parser("publicar", help="crea la versión web del panel")
    p.add_argument("carpeta")
    p = sub.add_parser("contactos", help="busca web, correo y teléfono de las empresas que ganan")
    p.add_argument("--minutos", type=float, default=20)
    sub.add_parser("correo", help="envía por correo las que no se han avisado")
    sub.add_parser("programar", help="enseña cómo lanzarlo cada mañana")
    o = a.parse_args()

    if o.orden == "actualizar":
        r = actualizar(o.dias, lambda t: print(f"  {datetime.now():%H:%M:%S} {t}", flush=True), o.minutos)
        if r is None:
            raise SystemExit("Ya hay una búsqueda en marcha.")
        print(f"Leídos {r['leidas']} anuncios, {r['nuevas']} nuevas para ti.")
        if o.correo:
            with closing(abrir()) as db:
                enviar_correo(leer_config(), db)
        if len(r["errores"]) == len(FUENTES):
            raise SystemExit(1)
    elif o.orden == "publicar":
        publicar(o.carpeta)
    elif o.orden == "contactos":
        buscar_contactos(o.minutos)
    elif o.orden == "correo":
        with closing(abrir()) as db:
            enviar_correo(leer_config(), db)
    elif o.orden == "importar":
        importar(o.fichero)
    elif o.orden == "programar":
        programar()
    else:
        abrir_panel(not getattr(o, "sin_navegador", False))


if __name__ == "__main__":
    main()
