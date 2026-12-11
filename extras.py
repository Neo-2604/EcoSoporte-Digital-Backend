"""
EcoSoporte Digital · módulos adicionales
  1. Actividad:  visitas a la web/app y usuarios conectados (presencia por "latido").
  2. Chatbot:    asistente público para venta de componentes y solicitud de servicios (guarda en la BD).
  3. Remoto:     soporte remoto por SSH (hosts autorizados, aprobación, auditoría, escalamiento a visita).
  4. App técnicos: página de descarga de la app móvil.

Se conecta desde app.py con:  extras.setup(app, db, api_auth, roles_required, ticket_code)
PostgreSQL. El SQL de este módulo se escribe con marcadores "?" y un adaptador los convierte a %s.
"""
import json, os, re, secrets, threading
import urllib.request
from datetime import datetime, timedelta
from functools import wraps
from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, session, url_for

bp = Blueprint("extras", __name__)
_appdb = _api_auth = _roles_required = None


class _Res:
    def __init__(self, cur, lastrowid=None): self._cur, self.lastrowid = cur, lastrowid
    def fetchone(self): return self._cur.fetchone() if self._cur.description else None
    def fetchall(self): return self._cur.fetchall() if self._cur.description else []
    def __iter__(self): return iter(self.fetchall())


class _Q:
    """Adaptador sobre la conexión de app.py: acepta "?" y entrega lastrowid en los INSERT."""
    def __init__(self, conn): self.c = conn
    def execute(self, sql, params=()):
        s = sql.replace("%", "%%").replace("?", "%s")
        ret = s.lstrip().upper().startswith("INSERT") and "RETURNING" not in s.upper()
        if ret: s = s.rstrip().rstrip(";") + " RETURNING id"
        cur = self.c.execute(s, tuple(params))
        if ret:
            row = cur.fetchone(); return _Res(cur, row["id"] if row else None)
        return _Res(cur)
    def commit(self): self.c.commit()
    def rollback(self): self.c.rollback()


def _db():
    if "_xq" not in g: g._xq = _Q(_appdb())
    return g._xq


def _int(v, default=0):
    try: return int(str(v).strip())
    except (TypeError, ValueError): return default


LEAD_STATUSES = ["Nuevo", "Contactado", "Cita agendada", "Comprado", "Descartado"]
REMOTE_STATUSES = ["Solicitada", "Aprobada", "Activa", "Cerrada", "Escalada", "Rechazada", "Expirada"]
PROFILE_COLUMNS = ["tech_code", "document_id", "birth_date", "address", "city", "emergency_name", "emergency_phone",
                   "hire_date", "specialties", "bio"]
PRIVATE_FIELDS = ["document_id", "birth_date", "address", "city", "emergency_name", "emergency_phone", "hire_date"]
CODE_PREFIX = {"Técnico": "TEC", "Soporte TI": "STI", "Administrador": "ADM"}
ONLINE_SECONDS = 150            # se considera conectado si hubo un latido en los últimos 2,5 minutos
REMOTE_APPROVAL_MINUTES = 60    # una sesión aprobada debe iniciarse dentro de esta ventana
REMOTE_MAX_ACTIVE_HOURS = 4     # una sesión activa se marca expirada pasado este tiempo


def now():
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


def _ago(seconds):
    return (datetime.utcnow() - timedelta(seconds=seconds)).strftime("%Y-%m-%d %H:%M:%S")


# ------------------------------------------------------------------ autenticación mixta (sesión web o token de la app)
def _current_user_soft():
    """Usuario si hay sesión web o token válido; None si es visitante anónimo."""
    h = request.headers.get("Authorization", "")
    if h.startswith("Bearer "):
        probe = _api_auth(lambda: None)
        if probe() is None:
            return g.user
        return None
    if session.get("user_id"):
        u = _db().execute("SELECT * FROM users WHERE id=? AND active", (session["user_id"],)).fetchone()
        return u
    return None


def api_roles(*roles):
    """Endpoint JSON para la app (token) o la web (sesión), limitado a ciertos roles."""
    def deco(fn):
        @wraps(fn)
        def w(*a, **k):
            u = _current_user_soft()
            if not u:
                return jsonify(error="No autenticado"), 401
            g.user = u
            if roles and u["role"] not in roles:
                return jsonify(error="No tienes permiso para esta acción"), 403
            return fn(*a, **k)
        return w
    return deco


def page_roles(*roles):
    """Página web protegida por rol (usa roles_required de app.py, resuelto al momento de la petición)."""
    def deco(fn):
        @wraps(fn)
        def w(*a, **k):
            return _roles_required(*roles)(fn)(*a, **k)
        return w
    return deco


def _clip(s, n):
    return (s or "").strip()[:n]


# =================================================================== NOTIFICACIONES
def notify(c, kind, title, body=None, actor_id=None, actor_name=None, target_user_id=None, ticket_id=None):
    """Registra un aviso. Sin destinatario: lo ven el administrador y Soporte TI; con destinatario: solo esa persona.
    `c` puede ser la conexión de app.py o el adaptador del módulo."""
    q = c if isinstance(c, _Q) else _Q(c)
    q.execute("INSERT INTO notifications(kind,title,body,actor_id,actor_name,target_user_id,ticket_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
              (kind, _clip(title, 160), _clip(body, 300) or None, actor_id, actor_name, target_user_id, ticket_id, now()))
    try:  # el aviso push nunca debe romper la operación principal
        _push_notification(q, kind, title, body, actor_id, target_user_id, ticket_id)
    except Exception:
        pass


# ---- Avisos push al celular (Expo Push Service → Firebase/FCM), también con la app cerrada
EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"


def _send_push_http(messages):
    """Envía los mensajes a Expo. Devuelve la lista de tokens que Expo marcó como no válidos.
    Deja en el registro del servidor (Render → Logs) el resultado de cada envío para poder ver fallas y demoras."""
    import logging, time
    log = logging.getLogger("push")
    req = urllib.request.Request(EXPO_PUSH_URL, data=json.dumps(messages).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8")).get("data", [])
    ms = int((time.time() - t0) * 1000)
    for m, d in zip(messages, data):
        tail = str(m["to"])[-8:]
        if d.get("status") == "ok":
            log.warning("PUSH ok %s dest=...%s expo=%dms", (m.get("data") or {}).get("kind"), tail, ms)
        else:
            log.warning("PUSH FALLO dest=...%s detalle=%s", tail, json.dumps(d)[:300])
    return [m["to"] for m, d in zip(messages, data)
            if d.get("status") == "error" and (d.get("details") or {}).get("error") == "DeviceNotRegistered"]


_send_push = _send_push_http  # las pruebas lo reemplazan


def _push_notification(q, kind, title, body, actor_id, target_user_id, ticket_id):
    if target_user_id:
        rows = q.execute("SELECT p.token FROM push_tokens p JOIN users u ON u.id=p.user_id WHERE p.user_id=? AND u.active", (target_user_id,)).fetchall()
    else:  # conexiones y tickets nuevos: administrador y Soporte TI, menos quien lo generó
        rows = q.execute("SELECT p.token FROM push_tokens p JOIN users u ON u.id=p.user_id WHERE u.active AND u.role IN ('Administrador','Soporte TI') "
                         "AND p.user_id<>?", (actor_id or 0,)).fetchall()
    tokens = [r["token"] for r in rows]
    if not tokens:
        return
    data = {"kind": kind}
    if ticket_id: data["ticket_id"] = ticket_id
    messages = [{"to": t, "title": _clip(title, 120), "body": _clip(body, 180) or None, "sound": "default",
                 "channelId": "avisos", "priority": "high", "ttl": 3600, "data": data} for t in tokens]
    from flask import current_app
    app = current_app._get_current_object()

    def run():
        try:
            bad = _send_push(messages)
        except Exception:
            return
        if bad:
            try:
                with app.app_context():
                    conn = _appdb()
                    conn.execute("DELETE FROM push_tokens WHERE token = ANY(%s)", (bad,))
                    conn.commit()
            except Exception:
                app.logger.warning("No se pudieron limpiar los tokens push vencidos.")
    if current_app_testing():
        run()  # en pruebas se ejecuta en el mismo hilo para poder comprobarlo
    else:
        threading.Thread(target=run, daemon=True).start()


def current_app_testing():
    from flask import current_app
    return bool(current_app.config.get("TESTING"))


@bp.post("/api/v1/push/register")
@api_roles()
def api_push_register():
    d = request.get_json(silent=True) or {}
    token = _clip(d.get("token"), 200)
    if not re.fullmatch(r"(Exponent|Expo)PushToken\[[A-Za-z0-9_\-]+\]", token):
        return jsonify(error="Token de notificaciones no válido"), 400
    c = _db()
    c.execute("DELETE FROM push_tokens WHERE token=?", (token,))
    c.execute("INSERT INTO push_tokens(user_id,token,platform,updated_at) VALUES(?,?,?,?)",
              (g.user["id"], token, _clip(d.get("platform"), 20) or "android", now()))
    c.commit()
    return jsonify(ok=True)


@bp.post("/api/v1/push/unregister")
@api_roles()
def api_push_unregister():
    d = request.get_json(silent=True) or {}
    token = _clip(d.get("token"), 200)
    c = _db()
    c.execute("DELETE FROM push_tokens WHERE token=? AND user_id=?", (token, g.user["id"]))
    c.commit()
    return jsonify(ok=True)


def _notif_where(user):
    """Condición SQL de lo que puede ver esta persona (sin lo que ya borró con «Borrar todas»)."""
    cleared = _db().execute("SELECT cleared_id FROM notif_state WHERE user_id=?", (user["id"],)).fetchone()
    base = "n.id>%d AND " % int(cleared["cleared_id"] if cleared else 0)
    if user["role"] in ("Administrador", "Soporte TI"):
        return base + "(n.target_user_id IS NULL OR n.target_user_id=?) AND COALESCE(n.actor_id,0)<>?", [user["id"], user["id"]]
    return base + "n.target_user_id=?", [user["id"]]


@bp.get("/api/v1/notifications")
@api_roles()
def api_notifications():
    c = _db(); u = g.user
    where, args = _notif_where(u)
    after = _int(request.args.get("after"), 0)
    rows = c.execute(f"SELECT n.id, n.kind, n.title, n.body, n.actor_name, n.ticket_id, n.created_at FROM notifications n "
                     f"WHERE {where} AND n.id>? ORDER BY n.id DESC LIMIT 40", (*args, after)).fetchall()
    st = c.execute("SELECT last_seen_id FROM notif_state WHERE user_id=?", (u["id"],)).fetchone()
    seen = st["last_seen_id"] if st else 0
    unread = c.execute(f"SELECT COUNT(*) AS n FROM notifications n WHERE {where} AND n.id>?", (*args, seen)).fetchone()["n"]
    return jsonify(items=[dict(r) for r in rows], unread=unread, seen=seen)


@bp.post("/api/v1/notifications/read")
@api_roles()
def api_notifications_read():
    d = request.get_json(silent=True) or {}
    c = _db(); u = g.user
    upto = _int(d.get("upto"), 0)
    if not upto:
        upto = c.execute("SELECT COALESCE(MAX(id),0) AS m FROM notifications").fetchone()["m"]
    c.execute("INSERT INTO notif_state(user_id,last_seen_id) VALUES(?,?) ON CONFLICT (user_id) DO UPDATE SET last_seen_id=GREATEST(notif_state.last_seen_id, EXCLUDED.last_seen_id) RETURNING user_id",
              (u["id"], upto))
    c.commit()
    return jsonify(ok=True)


@bp.post("/api/v1/notifications/clear")
@api_roles()
def api_notifications_clear():
    """Borra (para esta persona) todas las notificaciones recibidas hasta ahora."""
    c = _db(); u = g.user
    top = c.execute("SELECT COALESCE(MAX(id),0) AS m FROM notifications").fetchone()["m"]
    c.execute("INSERT INTO notif_state(user_id,last_seen_id,cleared_id) VALUES(?,?,?) ON CONFLICT (user_id) DO UPDATE SET "
              "cleared_id=GREATEST(notif_state.cleared_id, EXCLUDED.cleared_id), last_seen_id=GREATEST(notif_state.last_seen_id, EXCLUDED.last_seen_id) RETURNING user_id",
              (u["id"], top, top))
    c.commit()
    return jsonify(ok=True)


# =================================================================== 1. ACTIVIDAD
@bp.route("/api/v1/ping", methods=["POST", "OPTIONS"])
def ping():
    """Latido de presencia. Lo envía la web cada minuto y la app al abrirse/cambiar de pantalla."""
    if request.method == "OPTIONS":
        return ("", 204)
    d = request.get_json(silent=True) or {}
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(d.get("sid") or ""))[:64]
    if len(sid) < 8:
        return jsonify(error="sid inválido"), 400
    kind = "app" if d.get("kind") == "app" else "web"
    path = _clip(d.get("path"), 200)
    u = _current_user_soft()
    uid = u["id"] if u else None
    c = _db(); t = now()
    row = c.execute("SELECT id, path, user_id, last_seen FROM presence WHERE session_key=?", (sid,)).fetchone()
    came_online = False
    if row:
        c.execute("UPDATE presence SET last_seen=?, path=?, user_id=COALESCE(?, user_id) WHERE id=?", (t, path, uid, row["id"]))
        new_view = bool(d.get("view")) and path != (row["path"] or "")
        came_online = bool(uid) and (not row["user_id"] or (row["last_seen"] or "") < _ago(ONLINE_SECONDS))
    else:
        came_online = bool(uid)
        c.execute("INSERT INTO presence(session_key,kind,user_id,path,user_agent,first_seen,last_seen) VALUES(?,?,?,?,?,?,?)",
                  (sid, kind, uid, path, _clip(request.headers.get("User-Agent"), 160), t, t))
        new_view = True
    if new_view and path:
        c.execute("INSERT INTO page_views(session_key,kind,user_id,path,created_at) VALUES(?,?,?,?,?)", (sid, kind, uid, path, t))
    if came_online and u:
        # no repite el aviso si esa persona ya generó uno en los últimos 10 minutos
        recent = c.execute("SELECT 1 AS x FROM notifications WHERE kind='conexion' AND actor_id=? AND created_at>=? LIMIT 1",
                           (uid, _ago(600))).fetchone()
        if not recent:
            role = "Cliente" if u["role"] == "Usuario" else u["role"]
            notify(c, "conexion", f"{u['name']} se conectó", f"{role} · desde {'la app' if kind == 'app' else 'la web'}",
                   actor_id=uid, actor_name=u["name"])
    c.commit()
    return jsonify(ok=True)


def activity_data():
    c = _db(); t_online = _ago(ONLINE_SECONDS)
    online = c.execute("SELECT p.kind, p.path, p.last_seen, p.first_seen, u.name, u.role FROM presence p LEFT JOIN users u ON u.id=p.user_id "
                       "WHERE p.last_seen>=? ORDER BY p.last_seen DESC", (t_online,)).fetchall()
    online = [dict(r) for r in online]
    today = now()[:10]
    since = (datetime.utcnow() - timedelta(days=6)).strftime("%Y-%m-%d")
    views = [dict(r) for r in c.execute("SELECT session_key, kind, user_id, path, created_at FROM page_views WHERE created_at>=?", (since + " 00:00:00",)).fetchall()]
    by_day = {}
    for i in range(7):
        by_day[(datetime.utcnow() - timedelta(days=6 - i)).strftime("%Y-%m-%d")] = {"views": 0, "visitors": set()}
    pages = {}
    for v in views:
        day = v["created_at"][:10]
        if day in by_day:
            by_day[day]["views"] += 1; by_day[day]["visitors"].add(v["session_key"])
        pages[v["path"]] = pages.get(v["path"], 0) + 1
    days = [{"day": d, "views": x["views"], "visitors": len(x["visitors"])} for d, x in by_day.items()]
    top = sorted(({"path": p, "n": n} for p, n in pages.items()), key=lambda r: -r["n"])[:8]
    last_users = [dict(r) for r in c.execute(
        "SELECT u.name, u.email, u.role, MAX(p.last_seen) last_seen, COUNT(p.id) sessions FROM presence p JOIN users u ON u.id=p.user_id "
        "GROUP BY u.id, u.name, u.email, u.role ORDER BY last_seen DESC LIMIT 15").fetchall()]
    today_views = by_day.get(today, {"views": 0, "visitors": set()})
    return {
        "online_total": len(online),
        "online_app": sum(1 for o in online if o["kind"] == "app"),
        "online_web": sum(1 for o in online if o["kind"] == "web"),
        "online_users": [o for o in online if o["name"]],
        "online_anonymous": sum(1 for o in online if not o["name"]),
        "today_views": today_views["views"], "today_visitors": len(today_views["visitors"]),
        "days": days, "top_pages": top, "last_users": last_users, "now": now(),
    }


@bp.get("/api/v1/activity")
@api_roles("Administrador")
def api_activity():
    return jsonify(activity_data())


# =================================================================== 2. CHATBOT
COMPONENTS = ["Memoria RAM", "Disco / SSD", "Procesador", "Tarjeta madre", "Fuente de poder", "Tarjeta gráfica", "Pantalla", "Otro"]
CONDITIONS = ["Funciona bien", "Con fallas", "Solo para repuestos"]
SERVICES = ["Mantenimiento de equipos", "Soporte remoto", "Visita técnica", "Redes y cableado", "Otro servicio"]
TIMES = ["Mañana", "Tarde", "Cualquier horario"]
FAQ = {
    "¿Cómo funciona el soporte?": "Registras tu empresa, creas tickets y un técnico los atiende según la prioridad. Puedes seguir el estado desde tu cuenta.",
    "¿Cómo registro mi empresa?": "Usa el botón «Registrar empresa» del menú superior. Con tu cuenta podrás crear y consultar tickets.",
    "¿Cuánto cuesta?": "Los precios y planes están por definir. Déjanos tus datos en «Solicitar un servicio» y te enviamos una cotización.",
    "¿Qué datos usan de mí?": "Solo los que escribes aquí, para contactarte por tu solicitud. Puedes leer las políticas en la sección «Políticas».",
}
MAIN = ["Vender mis componentes", "Solicitar un servicio", "Preguntas frecuentes", "Hablar con una persona"]
YES = "Sí, acepto"
CONSENT_TEXT = "¿Autorizas que EcoSoporte Digital use estos datos para contactarte por esta solicitud? (Ley 1581 de 2012)"


def _menu(prefix=None):
    return {"replies": ([prefix] if prefix else []) + ["¿En qué te puedo ayudar?"], "options": MAIN}


def _digits(s):
    return re.sub(r"\D", "", s or "")


# Cada paso: (clave, pregunta, opciones | None, validador)
FLOWS = {
    "venta": [
        ("subject", "¿Qué componente quieres vender?", COMPONENTS, None),
        ("details", "Escribe la marca y el modelo (si no los sabes, escribe «no sé»).", None, "text"),
        ("condition", "¿En qué estado está?", CONDITIONS, None),
        ("quantity", "¿Cuántas unidades tienes?", None, "number"),
        ("city", "¿En qué ciudad te encuentras?", None, "text"),
        ("name", "¿Cuál es tu nombre?", None, "text"),
        ("phone", "¿A qué número de celular te contactamos?", None, "phone"),
        ("email", "¿Tu correo? (opcional: escribe «omitir»)", None, "email_opt"),
        ("preferred_time", "¿En qué horario prefieres que te llamemos?", TIMES, None),
    ],
    "servicio": [
        ("subject", "¿Qué servicio necesitas?", SERVICES, None),
        ("company", "¿Cómo se llama tu empresa?", None, "text"),
        ("name", "¿Cuál es tu nombre?", None, "text"),
        ("phone", "¿A qué número de celular te contactamos?", None, "phone"),
        ("email", "¿Tu correo? (opcional: escribe «omitir»)", None, "email_opt"),
        ("details", "Cuéntanos brevemente qué necesitas.", None, "text"),
        ("preferred_time", "¿En qué horario prefieres que te llamemos?", TIMES, None),
    ],
    "persona": [
        ("name", "¿Cuál es tu nombre?", None, "text"),
        ("phone", "¿A qué número de celular te contactamos?", None, "phone"),
        ("details", "¿Sobre qué quieres hablar?", None, "text"),
    ],
}
FLOW_KIND = {"venta": "Venta de componente", "servicio": "Servicio", "persona": "Contacto"}


def _validate(kind, text):
    t = _clip(text, 400)
    if kind == "text":
        return (t, None) if t else (None, "Necesito una respuesta para continuar.")
    if kind == "number":
        n = _digits(t)
        return (n[:4], None) if n and int(n) > 0 else (None, "Escribe un número, por ejemplo 2.")
    if kind == "phone":
        n = _digits(t)
        return (n, None) if 7 <= len(n) <= 15 else (None, "Escribe un número de celular válido (7 a 15 dígitos).")
    if kind == "email_opt":
        if t.lower() in ("omitir", "no", "ninguno", ""):
            return "", None
        return (t, None) if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", t) else (None, "Ese correo no parece válido. Escríbelo de nuevo o escribe «omitir».")
    return t, None


def _step(flow, i, data):
    """Siguiente pregunta del flujo o el consentimiento al terminar."""
    steps = FLOWS[flow]
    if i < len(steps):
        key, q, opts, _ = steps[i]
        return {"replies": [q], "options": opts or []}
    return {"replies": [CONSENT_TEXT], "options": [YES, "No, cancelar"]}


def _chat_reply(sess, text):
    state, data = sess["state"], json.loads(sess["data"] or "{}")
    text = _clip(text, 400)
    low = text.lower()
    if low in ("menú", "menu", "inicio", "cancelar", "volver") and state != "menu":
        return "menu", {}, _menu("Listo, volvemos al inicio.")
    if state == "menu":
        flow = {"Vender mis componentes": "venta", "Solicitar un servicio": "servicio", "Hablar con una persona": "persona"}.get(text)
        if not flow:
            if text == "Preguntas frecuentes" or "pregunta" in low or "ayuda" in low:
                return "faq", {}, {"replies": ["Estas son las dudas más comunes:"], "options": list(FAQ) + ["Volver al menú"]}
            if any(w in low for w in ("vender", "venta", "componente", "ram", "disco", "tarjeta")):
                flow = "venta"
            elif any(w in low for w in ("servicio", "soporte", "mantenimiento", "visita", "cotiz")):
                flow = "servicio"
            elif any(w in low for w in ("persona", "asesor", "humano", "llamar")):
                flow = "persona"
        if flow:
            intro = {"venta": "Perfecto, te ayudo a registrar tu solicitud de venta. Un asesor evaluará tus componentes y te contactará con una oferta.",
                     "servicio": "Con gusto. Registremos tu solicitud para que te contactemos.",
                     "persona": "Claro, dejemos tus datos y una persona del equipo te contactará."}[flow]
            data = {"flow": flow, "i": 0, "answers": {}}
            r = _step(flow, 0, data); r["replies"] = [intro] + r["replies"]
            return "flow", data, r
        return "menu", {}, _menu("No estoy seguro de haber entendido. Elige una opción:")
    if state == "faq":
        if text in FAQ:
            return "faq", {}, {"replies": [FAQ[text]], "options": list(FAQ) + ["Volver al menú"]}
        return "menu", {}, _menu()
    if state == "flow":
        flow, i = data["flow"], data["i"]
        steps = FLOWS[flow]
        if i < len(steps):
            key, q, opts, vk = steps[i]
            if opts:
                if text not in opts:
                    return "flow", data, {"replies": ["Por favor elige una de las opciones."], "options": opts}
                val = text
            else:
                val, err = _validate(vk, text)
                if err:
                    return "flow", data, {"replies": [err], "options": []}
            data["answers"][key] = val; data["i"] = i + 1
            return "flow", data, _step(flow, data["i"], data)
        # confirmación de consentimiento
        if text == YES:
            return "done", data, {"replies": [], "options": [], "save": True}
        return "menu", {}, _menu("Entendido, no guardé nada.")
    return "menu", {}, _menu()


def _save_lead(c, sess_id, data):
    a = data["answers"]; t = now()
    cur = c.execute(
        "INSERT INTO leads(kind,name,phone,email,company,city,subject,details,quantity,condition,preferred_time,consent,session_id,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (FLOW_KIND[data["flow"]], a.get("name"), a.get("phone"), a.get("email") or None, a.get("company"), a.get("city"),
         a.get("subject"), a.get("details"), a.get("quantity"), a.get("condition"), a.get("preferred_time"), 1, sess_id, t, t))
    return cur.lastrowid


def _log(c, sess_id, sender, text):
    c.execute("INSERT INTO chat_messages(session_id,sender,text,created_at) VALUES(?,?,?,?)", (sess_id, sender, text, now()))


@bp.post("/api/chat/start")
def chat_start():
    c = _db(); token = secrets.token_urlsafe(24); t = now()
    cur = c.execute("INSERT INTO chat_sessions(token,created_at,updated_at) VALUES(?,?,?)", (token, t, t))
    greeting = "¡Hola! Soy el asistente de EcoSoporte Digital."
    r = _menu(greeting)
    _log(c, cur.lastrowid, "bot", " ".join(r["replies"]))
    c.commit()
    return jsonify(token=token, **r)


@bp.post("/api/chat/message")
def chat_message():
    d = request.get_json(silent=True) or {}
    c = _db()
    sess = c.execute("SELECT * FROM chat_sessions WHERE token=?", (str(d.get("token") or "")[:80],)).fetchone()
    if not sess:
        return jsonify(error="Sesión de chat no válida"), 404
    if sess["messages"] >= 120:
        return jsonify(replies=["Llegaste al límite de mensajes de esta conversación. Recarga la página para iniciar otra."], options=[], done=True)
    text = _clip(d.get("text"), 400)
    if not text:
        return jsonify(error="Mensaje vacío"), 400
    _log(c, sess["id"], "user", text)
    state, data, r = _chat_reply(sess, text)
    done = False
    if r.get("save"):
        lead_id = _save_lead(c, sess["id"], data)
        code = f"SOL-{datetime.utcnow().year}-{lead_id:04d}"
        r = {"replies": [f"¡Listo! Registré tu solicitud con el código {code}. Un asesor te contactará pronto.", "¿Necesitas algo más?"], "options": MAIN}
        state, data, done = "menu", {}, True
    for line in r["replies"]:
        _log(c, sess["id"], "bot", line)
    c.execute("UPDATE chat_sessions SET state=?, data=?, messages=messages+1, updated_at=? WHERE id=?",
              (state, json.dumps(data, ensure_ascii=False), now(), sess["id"]))
    c.commit()
    return jsonify(replies=r["replies"], options=r.get("options", []), done=done)


# ---- Gestión de solicitudes (Administrador y Soporte TI)
def _leads_query(status=None):
    sql = ("SELECT l.*, u.name assignee FROM leads l LEFT JOIN users u ON u.id=l.assigned_to")
    args = []
    if status in LEAD_STATUSES:
        sql += " WHERE l.status=?"; args.append(status)
    sql += " ORDER BY l.created_at DESC LIMIT 200"
    return [dict(r) for r in _db().execute(sql, args).fetchall()]


@bp.get("/api/v1/leads")
@api_roles("Administrador", "Soporte TI")
def api_leads():
    return jsonify(_leads_query(request.args.get("status")))


@bp.post("/api/v1/leads/<int:lid>")
@api_roles("Administrador", "Soporte TI")
def api_lead_update(lid):
    err = _apply_lead_update(lid, request.get_json(silent=True) or {})
    return (jsonify(error=err), 400) if err else jsonify(ok=True)


def _apply_lead_update(lid, d):
    c = _db()
    if not c.execute("SELECT id FROM leads WHERE id=?", (lid,)).fetchone():
        return "Solicitud no encontrada"
    status = d.get("status")
    if status not in LEAD_STATUSES:
        return "Estado no válido"
    appt = _clip(d.get("appointment_at"), 25).replace("T", " ") or None
    if appt and not re.fullmatch(r"\d{4}-\d{2}-\d{2}( \d{2}:\d{2}(:\d{2})?)?", appt):
        return "La fecha de la cita no es válida"
    assignee = d.get("assigned_to") or None
    if assignee and not c.execute("SELECT id FROM users WHERE id=? AND active AND role IN ('Administrador','Soporte TI','Técnico')", (assignee,)).fetchone():
        return "Responsable no válido"
    if status == "Cita agendada" and not appt:
        return "Indica la fecha y hora de la cita"
    c.execute("UPDATE leads SET status=?, appointment_at=?, assigned_to=?, notes=?, updated_at=? WHERE id=?",
              (status, appt, assignee, _clip(d.get("notes"), 1000), now(), lid))
    c.commit()
    return None


@bp.route("/solicitudes", methods=["GET", "POST"])
@page_roles("Administrador", "Soporte TI")
def leads_page():
    if request.method == "POST":
        err = _apply_lead_update(_int(request.form.get("lead_id")), request.form)
        flash(err or "Solicitud actualizada.", "error" if err else "success")
        return redirect(url_for("extras.leads_page", status=request.args.get("status", "")))
    status = request.args.get("status", "")
    staff = _db().execute("SELECT id,name,role FROM users WHERE active AND role IN ('Administrador','Soporte TI','Técnico') ORDER BY name").fetchall()
    counts = {s: 0 for s in LEAD_STATUSES}
    for r in _db().execute("SELECT status, COUNT(*) n FROM leads GROUP BY status").fetchall():
        counts[r["status"]] = r["n"]
    return render_template("leads.html", leads=_leads_query(status), statuses=LEAD_STATUSES, staff=staff, counts=counts, status=status)


# =================================================================== 3. SOPORTE REMOTO (SSH)
def _expire_old(c):
    t = now()
    c.execute("UPDATE remote_sessions SET status='Expirada', ended_at=? WHERE status='Aprobada' AND approved_at<?",
              (t, _ago(REMOTE_APPROVAL_MINUTES * 60)))
    c.execute("UPDATE remote_sessions SET status='Expirada', ended_at=? WHERE status='Activa' AND started_at<?",
              (t, _ago(REMOTE_MAX_ACTIVE_HOURS * 3600)))
    c.commit()


def _event(c, sid, action, detail=None):
    c.execute("INSERT INTO remote_events(session_id,user_id,action,detail,created_at) VALUES(?,?,?,?,?)",
              (sid, g.user["id"], action, _clip(detail, 500) or None, now()))


SESSION_SQL = ("SELECT s.*, tk.created_at ticket_created, h.name host_name, h.address, h.port, h.ssh_user, h.os, h.fingerprint, co.name company, "
               "COALESCE(tech.name, s.technician_name, 'Cuenta eliminada') technician, ap.name approver FROM remote_sessions s JOIN remote_hosts h ON h.id=s.host_id "
               "LEFT JOIN companies co ON co.id=h.company_id LEFT JOIN users tech ON tech.id=s.technician_id "
               "LEFT JOIN users ap ON ap.id=s.approved_by LEFT JOIN tickets tk ON tk.id=s.ticket_id")


def _sessions(where="1=1", args=()):
    return [dict(r) for r in _db().execute(SESSION_SQL + f" WHERE {where} ORDER BY s.created_at DESC LIMIT 100", list(args)).fetchall()]


def _visible_where():
    u = g.user
    return ("1=1", []) if u["role"] in ("Administrador", "Soporte TI") else ("s.technician_id=?", [u["id"]])


def _connection_info(s):
    """Datos para que el técnico abra SSH desde SU equipo. El sistema nunca guarda claves ni contraseñas."""
    jump = os.environ.get("SSH_BASTION", "").strip()
    cmd = f"ssh {'-J ' + jump + ' ' if jump else ''}-p {s['port']} {s['ssh_user']}@{s['address']}"
    return {"command": cmd, "host": s["address"], "port": s["port"], "user": s["ssh_user"],
            "fingerprint": s["fingerprint"], "bastion": jump or None}


def _hosts_for(user):
    c = _db()
    if user["role"] in ("Administrador", "Soporte TI"):
        rows = c.execute("SELECT h.*, co.name company FROM remote_hosts h LEFT JOIN companies co ON co.id=h.company_id WHERE h.active ORDER BY h.name").fetchall()
    else:  # el técnico solo ve equipos de empresas con tickets asignados a él
        rows = c.execute("SELECT h.*, co.name company FROM remote_hosts h LEFT JOIN companies co ON co.id=h.company_id WHERE h.active AND h.company_id IN "
                         "(SELECT DISTINCT company_id FROM tickets WHERE assigned_to=? AND company_id IS NOT NULL AND status NOT IN ('Resuelto','Cerrado')) ORDER BY h.name",
                         (user["id"],)).fetchall()
    return [dict(r) for r in rows]


def _create_session(host_id, ticket_id, reason):
    c = _db(); u = g.user
    reason = _clip(reason, 500)
    if len(reason) < 10:
        return None, "Explica el motivo (mínimo 10 caracteres)."
    if host_id not in [h["id"] for h in _hosts_for(u)]:
        return None, "No tienes autorización sobre ese equipo."
    ticket_id = _int(ticket_id) or None
    if ticket_id:
        t = c.execute("SELECT id, assigned_to FROM tickets WHERE id=?", (ticket_id,)).fetchone()
        if not t or (u["role"] == "Técnico" and t["assigned_to"] != u["id"]):
            return None, "El ticket no existe o no está asignado a ti."
    elif u["role"] == "Técnico":
        return None, "Selecciona el ticket que justifica la sesión."
    t = now(); auto = u["role"] in ("Administrador", "Soporte TI")
    cur = c.execute("INSERT INTO remote_sessions(host_id,ticket_id,technician_id,reason,status,approved_by,approved_at,created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (host_id, ticket_id, u["id"], reason, "Aprobada" if auto else "Solicitada", u["id"] if auto else None, t if auto else None, t))
    _event(c, cur.lastrowid, "Solicitud creada" + (" (aprobada automáticamente)" if auto else ""), reason)
    c.commit()
    return cur.lastrowid, None


def _notify_remote_client(c, s, title, body):
    """Avisa al cliente que creó el ticket de lo que pasa con el soporte remoto de su equipo."""
    if not s["ticket_id"]: return
    t = c.execute("SELECT created_by, created_at FROM tickets WHERE id=?", (s["ticket_id"],)).fetchone()
    if not t or not t["created_by"] or t["created_by"] == g.user["id"]: return
    year = str(t["created_at"] or "")[:4]
    code = f"TCK-{year if year.isdigit() else now()[:4]}-{int(s['ticket_id']):04d}"
    notify(c, "remoto", title.replace("{code}", code), body, actor_id=g.user["id"], actor_name=g.user["name"],
           target_user_id=t["created_by"], ticket_id=s["ticket_id"])


def _transition(sid, action, d):
    """Máquina de estados. Devuelve (mensaje_error | None)."""
    c = _db(); u = g.user
    s = c.execute("SELECT * FROM remote_sessions WHERE id=?", (sid,)).fetchone()
    if not s:
        return "Sesión no encontrada", 404
    coord = u["role"] in ("Administrador", "Soporte TI")
    if not coord and s["technician_id"] != u["id"]:
        return "Sesión no encontrada", 404
    st, t = s["status"], now()
    if action in ("approve", "reject"):
        if not coord: return "Solo Administrador o Soporte TI pueden decidir", 403
        if st != "Solicitada": return "La solicitud ya fue resuelta", 400
        if action == "approve":
            c.execute("UPDATE remote_sessions SET status='Aprobada', approved_by=?, approved_at=? WHERE id=?", (u["id"], t, sid))
            _event(c, sid, "Aprobada", f"Válida {REMOTE_APPROVAL_MINUTES} min para iniciar")
            _notify_remote_client(c, s, "Soporte remoto autorizado para tu ticket {code}",
                                  "El técnico se conectará a tu equipo en breve. Si no esperabas este soporte, avísanos.")
        else:
            c.execute("UPDATE remote_sessions SET status='Rechazada', approved_by=?, approved_at=?, ended_at=? WHERE id=?", (u["id"], t, t, sid))
            _event(c, sid, "Rechazada", d.get("note"))
    elif action == "start":
        if s["technician_id"] != u["id"]: return "Solo el técnico solicitante inicia la sesión", 403
        if st != "Aprobada": return "La sesión no está aprobada o ya expiró", 400
        c.execute("UPDATE remote_sessions SET status='Activa', started_at=? WHERE id=?", (t, sid))
        _event(c, sid, "Sesión iniciada", "El técnico abrió SSH desde su equipo")
        _notify_remote_client(c, s, "Soporte remoto en curso en tu ticket {code}", f"{u['name']} está atendiendo tu equipo de forma remota.")
    elif action in ("close", "escalate"):
        if st != "Activa": return "Solo se puede cerrar una sesión activa", 400
        summary = _clip(d.get("summary"), 1000)
        if len(summary) < 10: return "Describe qué hiciste (mínimo 10 caracteres)", 400
        if action == "close":
            c.execute("UPDATE remote_sessions SET status='Cerrada', ended_at=?, outcome='Resuelto', summary=? WHERE id=?", (t, summary, sid))
            _event(c, sid, "Sesión cerrada", summary)
            _notify_remote_client(c, s, "Terminó el soporte remoto de tu ticket {code}", summary[:160])
        else:
            c.execute("UPDATE remote_sessions SET status='Escalada', ended_at=?, outcome='Requiere visita presencial', summary=? WHERE id=?", (t, summary, sid))
            _event(c, sid, "Escalada a visita presencial", summary)
            _notify_remote_client(c, s, "Tu ticket {code} requiere visita presencial", summary[:160])
        if s["ticket_id"]:
            note = ("Soporte remoto finalizado: " if action == "close" else "Escalado a visita presencial tras soporte remoto: ") + summary
            c.execute("INSERT INTO ticket_updates(ticket_id,user_id,note,status) VALUES(?,?,?,?)", (s["ticket_id"], u["id"], note, "En espera" if action == "escalate" else None))
            if action == "escalate":
                c.execute("UPDATE tickets SET status='En espera', updated_at=CURRENT_TIMESTAMP WHERE id=?", (s["ticket_id"],))
    else:
        return "Acción no válida", 400
    c.commit()
    return None, 200


def _session_detail(sid):
    _expire_old(_db())
    w, a = _visible_where()
    rows = _sessions(f"s.id=? AND {w}", [sid] + a)
    if not rows: return None
    s = rows[0]
    s["events"] = [dict(r) for r in _db().execute(
        "SELECT e.action, e.detail, e.created_at, COALESCE(u.name, e.user_name, 'Cuenta eliminada') AS name FROM remote_events e LEFT JOIN users u ON u.id=e.user_id WHERE e.session_id=? ORDER BY e.id", (sid,)).fetchall()]
    s["connection"] = _connection_info(s) if s["status"] in ("Aprobada", "Activa") and s["technician_id"] == g.user["id"] else None
    return s


# ---- API (app y web)
@bp.get("/api/v1/remote/hosts")
@api_roles("Administrador", "Soporte TI", "Técnico")
def api_remote_hosts():
    return jsonify(_hosts_for(g.user))


@bp.post("/api/v1/remote/hosts")
@api_roles("Administrador", "Soporte TI")
def api_remote_host_create():
    err = _create_host(request.get_json(silent=True) or {})
    return (jsonify(error=err), 400) if err else (jsonify(ok=True), 201)


@bp.get("/api/v1/remote/sessions")
@api_roles("Administrador", "Soporte TI", "Técnico")
def api_remote_sessions():
    _expire_old(_db()); w, a = _visible_where()
    return jsonify(_sessions(w, a))


@bp.post("/api/v1/remote/sessions")
@api_roles("Administrador", "Soporte TI", "Técnico")
def api_remote_session_create():
    d = request.get_json(silent=True) or {}
    sid, err = _create_session(_int(d.get("host_id")), d.get("ticket_id"), d.get("reason"))
    return (jsonify(error=err), 400) if err else (jsonify(id=sid), 201)


@bp.get("/api/v1/remote/sessions/<int:sid>")
@api_roles("Administrador", "Soporte TI", "Técnico")
def api_remote_session(sid):
    s = _session_detail(sid)
    return jsonify(s) if s else (jsonify(error="No encontrada"), 404)


@bp.post("/api/v1/remote/sessions/<int:sid>/<action>")
@api_roles("Administrador", "Soporte TI", "Técnico")
def api_remote_action(sid, action):
    _expire_old(_db())
    err, code = _transition(sid, action, request.get_json(silent=True) or {})
    return (jsonify(error=err), code) if err else jsonify(ok=True)


def _create_host(d):
    c = _db()
    name, addr, user = _clip(d.get("name"), 80), _clip(d.get("address"), 120), _clip(d.get("ssh_user"), 40)
    if not (name and addr and user): return "Nombre, dirección y usuario SSH son obligatorios"
    if not re.fullmatch(r"[A-Za-z0-9._-]+", addr): return "La dirección solo puede tener letras, números, puntos y guiones"
    if not re.fullmatch(r"[a-z_][a-z0-9_-]*", user): return "Usuario SSH no válido (minúsculas, sin espacios)"
    port = _int(d.get("port"), 22)
    if not 1 <= port <= 65535: return "Puerto no válido"
    company = d.get("company_id") or None
    if company and not c.execute("SELECT id FROM companies WHERE id=?", (company,)).fetchone(): return "Empresa no válida"
    c.execute("INSERT INTO remote_hosts(name,company_id,address,port,ssh_user,os,fingerprint,notes,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
              (name, company, addr, port, user, _clip(d.get("os"), 40) or None, _clip(d.get("fingerprint"), 120) or None, _clip(d.get("notes"), 300) or None, g.user["id"], now()))
    c.commit()
    return None


# ---- Páginas web
@bp.route("/remoto")
@page_roles("Administrador", "Soporte TI", "Técnico")
def remote_page():
    c = _db(); _expire_old(c); w, a = _visible_where()
    tickets = []
    if g.user["role"] == "Técnico":
        tickets = [dict(r) for r in c.execute("SELECT id,title,created_at FROM tickets WHERE assigned_to=? AND status NOT IN ('Resuelto','Cerrado') ORDER BY id DESC", (g.user["id"],)).fetchall()]
    else:
        tickets = [dict(r) for r in c.execute("SELECT id,title,created_at FROM tickets WHERE status NOT IN ('Resuelto','Cerrado') ORDER BY id DESC LIMIT 100").fetchall()]
    return render_template("remote.html", sessions=_sessions(w, a), hosts=_hosts_for(g.user), tickets=tickets)


@bp.post("/remoto/nueva")
@page_roles("Administrador", "Soporte TI", "Técnico")
def remote_new():
    sid, err = _create_session(_int(request.form.get("host_id")), request.form.get("ticket_id"), request.form.get("reason"))
    if err:
        flash(err, "error"); return redirect(url_for("extras.remote_page"))
    flash("Solicitud registrada.", "success")
    return redirect(url_for("extras.remote_detail", sid=sid))


@bp.get("/remoto/<int:sid>")
@page_roles("Administrador", "Soporte TI", "Técnico")
def remote_detail(sid):
    s = _session_detail(sid)
    if not s: abort(404)
    return render_template("remote_detail.html", s=s)


@bp.post("/remoto/<int:sid>/<action>")
@page_roles("Administrador", "Soporte TI", "Técnico")
def remote_action(sid, action):
    _expire_old(_db())
    err, code = _transition(sid, action, request.form)
    if err and code == 404: abort(404)
    flash(err or "Listo.", "error" if err else "success")
    return redirect(url_for("extras.remote_detail", sid=sid))


@bp.route("/remoto/equipos", methods=["GET", "POST"])
@page_roles("Administrador", "Soporte TI")
def remote_hosts_page():
    c = _db()
    if request.method == "POST":
        if request.form.get("toggle"):
            c.execute("UPDATE remote_hosts SET active=NOT active WHERE id=?", (_int(request.form.get("toggle")),)); c.commit()
            flash("Estado del equipo actualizado.", "success")
        else:
            err = _create_host(request.form)
            flash(err or "Equipo registrado.", "error" if err else "success")
        return redirect(url_for("extras.remote_hosts_page"))
    hosts = c.execute("SELECT h.*, co.name company FROM remote_hosts h LEFT JOIN companies co ON co.id=h.company_id ORDER BY h.active DESC, h.name").fetchall()
    companies = c.execute("SELECT id,name FROM companies ORDER BY name").fetchall()
    return render_template("remote_hosts.html", hosts=hosts, companies=companies, bastion=os.environ.get("SSH_BASTION", ""))


# =================================================================== 4. ACTIVIDAD (página) y APP TÉCNICOS
@bp.get("/actividad")
@page_roles("Administrador")
def activity_page():
    return render_template("activity.html", a=activity_data())


def app_info():
    return {"download_url": os.environ.get("APP_DOWNLOAD_URL", "").strip() or None, "version": os.environ.get("APP_VERSION", "").strip() or None}


@bp.get("/api/v1/app-info")
def api_app_info():
    return jsonify(app_info())


@bp.get("/app-tecnicos")
@page_roles("Administrador", "Soporte TI", "Técnico")
def app_download_page():
    return render_template("app_download.html", info=app_info())



# =================================================================== PERFILES DEL PERSONAL
def _initials(name):
    import unicodedata
    clean = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    parts = [p for p in re.split(r"[^A-Za-z]+", clean) if p]
    if not parts: return "XX"
    first = parts[0][0]
    # primer apellido: 3.ª palabra si hay 4 (dos nombres + dos apellidos), 2.ª si hay 2-3
    surname = parts[2][0] if len(parts) >= 4 else (parts[1][0] if len(parts) > 1 else parts[0][-1])
    return (first + surname).upper()


def _expected_code(u):
    """ID de trabajo: PREFIJO-INICIALES-NNN. El número es el de la cuenta (único y estable), así dos personas nunca comparten ID
    y se puede buscar por el número. Los clientes no llevan ID."""
    return f"{CODE_PREFIX.get(u['role'], 'USR')}-{_initials(u['name'])}-{int(u['id']):03d}"


def assign_codes(conn, *, commit=True):
    """Deja a cada persona del personal con su ID vigente (según rol y número de cuenta) y quita el ID a los clientes.
    Recibe la conexión de app.py o un _Q."""
    c = conn if isinstance(conn, _Q) else _Q(conn)
    rows = c.execute("SELECT id, name, role, tech_code FROM users").fetchall()
    changed = False
    for u in rows:
        if u["role"] == "Usuario":
            want = None
        else:
            cur = u["tech_code"] or ""
            pref = CODE_PREFIX.get(u["role"], "USR") + "-"
            # se conserva si ya tiene el prefijo del rol y el número de su cuenta (las iniciales no obligan a cambiarlo)
            if cur.startswith(pref) and cur.endswith(f"-{int(u['id']):03d}") and re.fullmatch(r"[A-Z]{3}-[A-Z]{2}-\d{3}", cur):
                continue
            want = _expected_code(u)
        if want != u["tech_code"]:
            c.execute("UPDATE users SET tech_code=? WHERE id=?", (want, u["id"]))
            changed = True
    if changed and commit: c.commit()


def refresh_code_on_role_change(conn, uid, old_role, new_role):
    """Al cambiar el rol, el ID se rehace con el prefijo del nuevo rol (el número de cuenta se conserva)."""
    assign_codes(conn)


def _client_may_see(viewer, target):
    """Un cliente solo ve técnicos asignados a tickets de su empresa."""
    if not viewer["company_id"]: return False
    return bool(_db().execute("SELECT 1 AS x FROM tickets WHERE company_id=? AND assigned_to=? LIMIT 1",
                              (viewer["company_id"], target["id"])).fetchone())


def _profile_level(viewer, target):
    """full = todo (administrador o el propio usuario) · staff = datos de trabajo · contact = nombre, correo, teléfono y área · None = sin acceso."""
    if viewer["id"] == target["id"] or viewer["role"] == "Administrador": return "full"
    if viewer["role"] == "Soporte TI": return "staff"
    if viewer["role"] == "Técnico":
        if target["role"] != "Usuario": return "staff"
        # clientes de las empresas donde tiene tickets asignados
        ok = target["company_id"] and _db().execute("SELECT 1 AS x FROM tickets WHERE assigned_to=? AND company_id=? LIMIT 1", (viewer["id"], target["company_id"])).fetchone()
        return "contact" if ok else None
    if viewer["role"] == "Usuario":
        return "contact" if target["role"] == "Técnico" and _client_may_see(viewer, target) else None
    return None


def _profile_data(viewer, uid):
    c = _db()
    t = c.execute("SELECT u.*, co.name company_name FROM users u LEFT JOIN companies co ON co.id=u.company_id WHERE u.id=?", (uid,)).fetchone()
    if not t: return None, None
    level = _profile_level(viewer, t)
    if not level: return t, None
    d = {"id": t["id"], "name": t["name"], "email": t["email"], "phone": t["phone"], "area": t["area"], "level": level}
    if level in ("full", "staff"):
        d.update(role=t["role"], position=t["position"], tech_code=t["tech_code"], specialties=t["specialties"], bio=t["bio"],
                 company=t["company_name"], active=bool(t["active"]))
    if level == "full":
        d.update({k: t[k] for k in PRIVATE_FIELDS})
    if level in ("full", "staff") and t["role"] != "Usuario" and (level == "full" or viewer["role"] in ("Administrador", "Soporte TI")):
        d["stats"] = dict(c.execute(
            "SELECT COUNT(*) FILTER (WHERE status IN ('Abierto','En proceso','En espera')) AS abiertos, "
            "COUNT(*) FILTER (WHERE status IN ('Resuelto','Cerrado')) AS resueltos, COUNT(*) AS total FROM tickets WHERE assigned_to=?", (uid,)).fetchone())
        d["tickets"] = [dict(r) for r in c.execute(
            "SELECT id, title, status, priority, created_at FROM tickets WHERE assigned_to=? ORDER BY created_at DESC LIMIT 8", (uid,)).fetchall()]
    return t, d


def _login_user():
    return g.user


@bp.get("/api/v1/profiles/<int:uid>")
@api_roles()
def api_profile(uid):
    t, d = _profile_data(g.user, uid)
    if not t: return jsonify(error="No encontrado"), 404
    if not d: return jsonify(error="No tienes permiso para ver este perfil"), 403
    for tk in d.get("tickets", []): tk["created_at"] = str(tk["created_at"])[:19]
    return jsonify(d)


@bp.get("/perfil/<int:uid>")
@page_roles("Administrador", "Soporte TI", "Técnico", "Usuario")
def staff_profile(uid):
    t, d = _profile_data(g.user, uid)
    if not t: abort(404)
    if not d: abort(403)
    can_edit = g.user["role"] == "Administrador" or g.user["id"] == uid
    areas_list = sorted({"Soporte TI", "Infraestructura", "Seguridad", "Aplicaciones", "Datos", "Logística TI"} |
                        {r["area"] for r in _db().execute("SELECT DISTINCT area FROM users WHERE area IS NOT NULL AND role<>'Usuario'").fetchall() if r["area"]})
    return render_template("staff_profile.html", p=d, can_edit=can_edit, is_admin=g.user["role"] == "Administrador", areas_list=areas_list,
                           is_self=g.user["id"] == uid, private=PRIVATE_FIELDS)


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _admin_identity_fields(c, uid, src):
    """Nombre, correo y área (solo administrador). Devuelve (sets, args, error)."""
    sets, args = [], []
    if "name" in src:
        name = _clip(src.get("name"), 120)
        if not name: return [], [], "El nombre no puede quedar vacío."
        sets.append("name=?"); args.append(name)
    if "email" in src:
        email = _clip(src.get("email"), 160).lower()
        if not _EMAIL_RE.match(email): return [], [], "El correo no es válido."
        if c.execute("SELECT 1 AS x FROM users WHERE email=? AND id<>?", (email, uid)).fetchone():
            return [], [], "Ese correo ya está registrado en otra cuenta."
        sets.append("email=?"); args.append(email)
    if "area" in src:
        area = _clip(src.get("area"), 80)
        if area:
            sets.append("area=?"); args.append(area)
    return sets, args, None


@bp.post("/perfil/<int:uid>/editar")
@page_roles("Administrador", "Soporte TI", "Técnico", "Usuario")
def staff_profile_edit(uid):
    if g.user["role"] != "Administrador" and g.user["id"] != uid: abort(403)
    c = _db(); f = request.form
    sets, args = [], []
    if g.user["role"] == "Administrador":
        sets, args, err = _admin_identity_fields(c, uid, f)
        if err:
            flash(err, "error"); return redirect(url_for("extras.staff_profile", uid=uid))
    editable = ["specialties", "bio", "phone"] + PRIVATE_FIELDS + (["position"] if g.user["role"] == "Administrador" else [])
    limits = {"bio": 600, "specialties": 200, "address": 160, "emergency_name": 80}
    for k in editable:
        if k in f:
            v = _clip(f.get(k), limits.get(k, 80))
            if k in ("birth_date", "hire_date") and v and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                flash("Las fechas deben tener formato AAAA-MM-DD.", "error"); return redirect(url_for("extras.staff_profile", uid=uid))
            sets.append(f"{k}=?"); args.append(v or None)
    if sets:
        c.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", (*args, uid)); c.commit()
        flash("Perfil actualizado.", "success")
    return redirect(url_for("extras.staff_profile", uid=uid))


@bp.post("/api/v1/profiles/<int:uid>/edit")
@api_roles()
def api_profile_edit(uid):
    """La app edita el perfil: el administrador cualquier perfil; cada persona, su propio contacto y especialidades."""
    if g.user["role"] != "Administrador" and g.user["id"] != uid:
        return jsonify(error="No tienes permiso para editar este perfil"), 403
    c = _db(); d = request.get_json(silent=True) or {}
    if not c.execute("SELECT 1 AS x FROM users WHERE id=?", (uid,)).fetchone():
        return jsonify(error="No encontrado"), 404
    sets, args = [], []
    if g.user["role"] == "Administrador":
        sets, args, err = _admin_identity_fields(c, uid, d)
        if err: return jsonify(error=err), 400
    editable = ["specialties", "bio", "phone"] + PRIVATE_FIELDS + (["position"] if g.user["role"] == "Administrador" else [])
    limits = {"bio": 600, "specialties": 200, "address": 160, "emergency_name": 80}
    for k in editable:
        if k in d:
            v = _clip(str(d.get(k) or ""), limits.get(k, 80))
            if k in ("birth_date", "hire_date") and v and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                return jsonify(error="Las fechas deben tener formato AAAA-MM-DD."), 400
            sets.append(f"{k}=?"); args.append(v or None)
    if sets:
        c.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", (*args, uid)); c.commit()
    return jsonify(ok=True)


# ---- Cambio de contraseña propio
@bp.route("/cuenta/seguridad", methods=["GET", "POST"])
@page_roles("Administrador", "Soporte TI", "Técnico", "Usuario")
def account_security():
    from werkzeug.security import check_password_hash, generate_password_hash
    if request.method == "POST":
        cur, new, rep = request.form.get("current", ""), request.form.get("new", ""), request.form.get("repeat", "")
        row = _db().execute("SELECT password_hash FROM users WHERE id=?", (g.user["id"],)).fetchone()
        if not check_password_hash(row["password_hash"], cur): flash("La contraseña actual no es correcta.", "error")
        elif len(new) < 10: flash("La nueva contraseña debe tener al menos 10 caracteres.", "error")
        elif new != rep: flash("La confirmación no coincide.", "error")
        else:
            _db().execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new), g.user["id"])); _db().commit()
            flash("Contraseña actualizada.", "success")
        return redirect(url_for("extras.account_security"))
    return render_template("account_security.html")


# =================================================================== registro
def _cotime(ts):
    """UTC guardado -> hora de Colombia (UTC-5) para mostrar."""
    if not ts: return "—"
    try:
        return (datetime.strptime(ts[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S") - timedelta(hours=5)).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ts


def setup(app, db, api_auth, roles_required, ticket_code):
    global _appdb, _api_auth, _roles_required
    _appdb, _api_auth, _roles_required = db, api_auth, roles_required
    app.add_template_filter(_cotime, "cotime")
    app.add_template_global(ticket_code, "ticket_code")
    app.register_blueprint(bp)
