// Copia común de lo que quitas, guardas y anotas en el panel, para verlo igual en todos tus dispositivos.
// La primera clave que llega se queda como dueña; a partir de ahí solo entra quien la tenga.
import { DurableObject } from "cloudflare:workers";

const ORIGEN = "https://angelorumep.github.io";
const ID = /^https:\/\/contrataciondelestado\.es\/sindicacion\/(licitacionesPerfilContratante|PlataformasAgregadasSinMenores)\/\d{1,12}$/;
const CLAVE = /^Bearer ([\w-]{43})$/;
const MAX_CUERPO = 1_000_000, MAX_MARCAS = 20_000;

const cabeceras = {
  "Access-Control-Allow-Origin": ORIGEN,
  "Access-Control-Allow-Methods": "POST",
  "Access-Control-Allow-Headers": "authorization, content-type",
  "Access-Control-Max-Age": "86400",
  "Cache-Control": "no-store",
  Vary: "Origin",
};
const responder = (estado, cuerpo) => Response.json(cuerpo, { status: estado, headers: cabeceras });
const resumen = async t => new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(t)));

export class Marcas extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    ctx.storage.sql.exec("CREATE TABLE IF NOT EXISTS marcas(id TEXT PRIMARY KEY, marca TEXT NOT NULL, nota TEXT NOT NULL, t INTEGER NOT NULL)");
  }

  // Junta lo que llega con lo que hay (vale lo último que se pulsó) y devuelve el total
  juntar(clave, lista) {
    const duena = this.ctx.storage.kv.get("clave");
    if (!duena) this.ctx.storage.kv.put("clave", clave);
    else if (!crypto.subtle.timingSafeEqual(duena, clave)) return null;
    const sql = this.ctx.storage.sql;
    let n = sql.exec("SELECT count(*) AS n FROM marcas").one().n;
    for (const [id, marca, nota, t] of lista) {
      const ya = sql.exec("SELECT marca, t FROM marcas WHERE id = ?", id).toArray()[0];
      if (ya ? t > ya.t || (t === ya.t && !ya.marca && marca) : n < MAX_MARCAS) {
        sql.exec("INSERT INTO marcas VALUES(?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET marca = excluded.marca, nota = excluded.nota, t = excluded.t", id, marca, nota, t);
        if (!ya) n++;
      }
    }
    return Object.fromEntries(sql.exec("SELECT * FROM marcas").toArray().map(({ id, ...m }) => [id, m]));
  }
}

function validar(cuerpo) {
  const ahora = Date.now(), lista = [];
  if (!cuerpo?.marcas || typeof cuerpo.marcas !== "object") return null;
  for (const [id, m] of Object.entries(cuerpo.marcas)) {
    if (!ID.test(id) || !["", "guardada", "descartada"].includes(m?.marca)) continue;
    const t = Number.isFinite(m.t) ? Math.min(Math.max(0, Math.floor(m.t)), ahora) : 0;
    lista.push([id, m.marca, String(m.nota ?? "").slice(0, 4000), t]);
  }
  return lista;
}

export default {
  async fetch(peticion, env) {
    if (peticion.method === "OPTIONS") return new Response(null, { status: 204, headers: cabeceras });
    if (peticion.method !== "POST") return responder(405, { error: "Solo admite POST" });
    if (peticion.headers.get("Origin") !== ORIGEN) return responder(403, { error: "Origen no permitido" });
    const clave = CLAVE.exec(peticion.headers.get("Authorization") || "")?.[1];
    if (!clave) return responder(401, { error: "Falta la clave" });
    // fetch pone siempre Content-Length; sin él no se lee nada
    const largo = Number(peticion.headers.get("Content-Length") ?? NaN);
    if (!(largo <= MAX_CUERPO)) return responder(413, { error: "Demasiado grande" });
    let lista = null;
    try { lista = validar(await peticion.json()); } catch { /* se responde abajo */ }
    if (!lista) return responder(400, { error: "No se entiende" });
    try {
      const marcas = await env.MARCAS.getByName(env.CAJA).juntar(await resumen(clave), lista);
      return marcas ? responder(200, { marcas }) : responder(401, { error: "Esa clave no vale" });
    } catch (e) {
      console.error(JSON.stringify({ mensaje: "No se han podido juntar las marcas", error: String(e) }));
      return responder(500, { error: "No se han podido guardar" });
    }
  },
};
