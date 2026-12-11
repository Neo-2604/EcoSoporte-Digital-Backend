"""
EcoSoporte Digital · Catálogo de productos y servicios y solicitudes de cotización.

  * Público: /catalogo (tarjetas + filtros), detalle y formulario de cotización (con consentimiento y validación).
  * Seguimiento: el solicitante consulta su estado con el código COT-AAAA-NNNN + su correo, o desde su cuenta.
  * Panel (Administrador): crear, editar, publicar y despublicar. Cotizaciones: Administrador y Soporte TI.
  * No hay pasarela de pagos ni precios inventados: cada ítem es «Cotización», «Precio fijo» o «Desde» según lo defina el administrador.
Los datos personales de quien cotiza solo los ven Administrador, Soporte TI y el propio solicitante.
"""
import re
from datetime import datetime, timedelta
from functools import wraps
from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for

import extras

bp = Blueprint("catalog", __name__, url_prefix="/catalogo")
_db = _roles = None

KINDS = ["Servicio", "Producto"]
PRICE_MODES = ["Cotización", "Precio fijo", "Desde"]
QUOTE_STATUSES = ["Nueva", "En revisión", "Cotización enviada", "Aceptada", "Rechazada", "Cerrada"]
VISIBLE_AMOUNT = ("Cotización enviada", "Aceptada")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[A-Za-z]{2,}$")
# Borradores iniciales tomados de la hoja «Precios referencia». NO se publican y NO llevan precio: el administrador decide.
DRAFTS = [
    ("Diagnóstico básico de computador", "Mantenimiento", "Revisión inicial del equipo y reporte del estado.", "Revisión inicial y reporte; repuestos y reparación se cotizan aparte."),
    ("Mantenimiento preventivo de PC", "Mantenimiento", "Limpieza y revisión periódica de equipos.", "Limpieza y revisión según el alcance acordado; repuestos no incluidos."),
    ("Mantenimiento correctivo", "Mantenimiento", "Diagnóstico y reparación de fallas.", "Diagnóstico y mano de obra inicial; piezas y licencias se cotizan aparte."),
    ("Soporte remoto", "Soporte", "Atención a distancia con autorización del cliente.", "Hasta 1 hora de atención remota con autorización; los excedentes se cotizan."),
    ("Plan mensual básico", "Planes", "Soporte recurrente para empresas pequeñas.", "Número de equipos, horas o tickets incluidos, horarios, exclusiones y ANS por definir antes de ofrecerlo."),
    ("Instalación y configuración de software", "Software", "Instalación de programas licenciados.", "Solo software legal y licenciado; las licencias no están incluidas."),
    ("Formateo e instalación de sistema operativo", "Software", "Reinstalación con licencia válida del cliente.", "Con licencia válida del cliente; el respaldo de información se cotiza aparte."),
]


def guard(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **k):
            return _roles(*roles)(fn)(*a, **k)
        return wrapper
    return deco


def _now():
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


def seed_defaults(c):
    if not c.execute("SELECT 1 FROM catalog_items LIMIT 1").fetchone():
        for i, (name, cat, summ, scope) in enumerate(DRAFTS):
            c.execute("""INSERT INTO catalog_items(kind,category,name,summary,scope,price_mode,published,sort_order,created_at,updated_at)
                         VALUES('Servicio',%s,%s,%s,%s,'Cotización',FALSE,%s,%s,%s)""", (cat, name, summ, scope, (i + 1) * 10, _now(), _now()))


def item_code(item_id):
    """Código visible y estable del producto/servicio (CAT-0001): sirve para buscarlo."""
    return f"CAT-{int(item_id):04d}"


CODE_RE = re.compile(r"^(?:cat-?|#)\s*0*(\d{1,9})$", re.I)


def _search_clause(q, args, cols=("name", "summary", "description")):
    """Busca por código (CAT-0001, cat1, #1) o por texto."""
    m = CODE_RE.match(q.strip())
    if m:
        args.append(int(m.group(1))); return "id=%s"
    args += [f"%{q}%"] * len(cols)
    return "(" + " OR ".join(f"{c} ILIKE %s" for c in cols) + ")"


def code(q):
    return f"COT-{q['created_at'][:4]}-{q['id']:04d}"


def _soft_user():
    """En páginas públicas: si hay sesión, usa el diseño de la plataforma con la persona identificada."""
    if g.get("user") is None and session.get("user_id"):
        u = _db().execute("SELECT * FROM users WHERE id=%s AND active", (session["user_id"],)).fetchone()
        if u: g.user = u
    return g.get("user")


def money(v):
    return "$" + f"{int(v):,}".replace(",", ".")


def price_label(it):
    if it["price_mode"] == "Cotización" or not it["price"]:
        return "Requiere cotización"
    base = money(it["price"]) + (f" {it['price_unit']}" if it["price_unit"] else "")
    return ("Desde " + base) if it["price_mode"] == "Desde" else base


def _is_admin():
    u = g.get("user"); return bool(u and u["role"] == "Administrador")


def _is_staff():
    u = g.get("user"); return bool(u and u["role"] in ("Administrador", "Soporte TI"))


# ------------------------------------------------------------------ catálogo público
@bp.route("/")
def index():
    _soft_user(); c = _db()
    q, kind, cat = request.args.get("q", "").strip()[:80], request.args.get("tipo", ""), request.args.get("categoria", "").strip()[:60]
    where, args = ["published"], []
    if kind in KINDS: where.append("kind=%s"); args.append(kind)
    if cat: where.append("category=%s"); args.append(cat)
    if q: where.append(_search_clause(q, args))
    items = c.execute(f"SELECT * FROM catalog_items WHERE {' AND '.join(where)} ORDER BY sort_order, name", args).fetchall()
    cats = [r["category"] for r in c.execute("SELECT DISTINCT category FROM catalog_items WHERE published AND category IS NOT NULL ORDER BY 1").fetchall()]
    return render_template("catalog.html", items=items, cats=cats, kinds=KINDS, q=q, kind=kind, cat=cat, price_label=price_label,
                           is_admin=_is_admin(), is_staff=_is_staff())


@bp.route("/consulta")
def general_request():
    _soft_user()
    return render_template("catalog_request.html", form={})


@bp.route("/<int:iid>")
def detail(iid):
    _soft_user(); c = _db()
    it = c.execute("SELECT * FROM catalog_items WHERE id=%s", (iid,)).fetchone()
    if not it or (not it["published"] and not _is_admin()): abort(404)
    return render_template("catalog_detail.html", it=it, price_label=price_label, is_admin=_is_admin(),
                           benefits=[b.strip() for b in (it["benefits"] or "").splitlines() if b.strip()], form={})


def _validate_quote(f):
    err, d = [], {}
    d["name"] = f.get("name", "").strip()
    d["email"] = f.get("email", "").strip().lower()
    d["phone"] = re.sub(r"[\s\-()+]", "", f.get("phone", "")).strip()
    d["company"] = f.get("company", "").strip()
    d["city"] = f.get("city", "").strip()
    d["quantity"] = f.get("quantity", "").strip()
    d["message"] = f.get("message", "").strip()
    if not 2 <= len(d["name"]) <= 120: err.append("Escribe tu nombre (2 a 120 caracteres).")
    if not EMAIL_RE.match(d["email"]): err.append("Escribe un correo electrónico válido.")
    if d["phone"] and not re.fullmatch(r"\d{7,15}", d["phone"]): err.append("El celular debe tener entre 7 y 15 dígitos.")
    if len(d["company"]) > 120 or len(d["city"]) > 80 or len(d["quantity"]) > 40: err.append("Alguno de los campos es demasiado largo.")
    if not 10 <= len(d["message"]) <= 1500: err.append("Cuéntanos qué necesitas (10 a 1500 caracteres).")
    if f.get("consent") != "1": err.append("Debes autorizar el tratamiento de tus datos para recibir la cotización.")
    return d, err


@bp.post("/cotizar")
def quote_submit():
    u = _soft_user(); c = _db()
    if request.form.get("website"):  # campo trampa para bots
        return redirect(url_for("catalog.index"))
    iid = request.form.get("item_id", "")
    it = c.execute("SELECT * FROM catalog_items WHERE id=%s AND published", (int(iid),)).fetchone() if iid.isdigit() else None
    d, err = _validate_quote(request.form)
    if not err:
        recent = c.execute("SELECT COUNT(*) n FROM quote_requests WHERE lower(email)=%s AND created_at>%s",
                           (d["email"], (datetime.utcnow() - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"))).fetchone()["n"]
        if recent >= 5: err.append("Recibimos varias solicitudes con este correo. Espera un momento e inténtalo de nuevo.")
    if err:
        for e in err: flash(e, "error")
        if it: return render_template("catalog_detail.html", it=it, price_label=price_label, is_admin=_is_admin(),
                                      benefits=[b.strip() for b in (it["benefits"] or "").splitlines() if b.strip()], form=request.form), 400
        return render_template("catalog_request.html", form=request.form), 400
    qid = c.execute("""INSERT INTO quote_requests(item_id,item_name,user_id,name,email,phone,company,city,quantity,message,consent,status,created_at,updated_at)
                       VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,TRUE,'Nueva',%s,%s) RETURNING id""",
                    (it["id"] if it else None, it["name"] if it else "Consulta general", u["id"] if u else None, d["name"], d["email"], d["phone"] or None,
                     d["company"] or None, d["city"] or None, d["quantity"] or None, d["message"], _now(), _now())).fetchone()["id"]
    c.execute("INSERT INTO quote_events(quote_id,user_name,status,note,public,created_at) VALUES(%s,%s,'Nueva','Solicitud recibida.',TRUE,%s)", (qid, d["name"], _now()))
    row = c.execute("SELECT * FROM quote_requests WHERE id=%s", (qid,)).fetchone()
    extras.notify(c, "cotizacion", f"Nueva solicitud de cotización {code(row)}", f"{d['name']} · {row['item_name']}", u["id"] if u else None, d["name"])
    c.commit()
    return redirect(url_for("catalog.quote_done", token=code(row), email=d["email"]))


@bp.route("/solicitud-enviada")
def quote_done():
    _soft_user()
    return render_template("catalog_done.html", token=request.args.get("token", "")[:20])


@bp.route("/seguimiento", methods=["GET", "POST"])
def tracking():
    u = _soft_user(); c = _db()
    mine = c.execute("SELECT * FROM quote_requests WHERE user_id=%s ORDER BY id DESC", (u["id"],)).fetchall() if u else []
    found = None
    if request.method == "POST":
        m = re.fullmatch(r"COT-\d{4}-0*(\d+)", request.form.get("code", "").strip().upper())
        email = request.form.get("email", "").strip().lower()
        row = c.execute("SELECT * FROM quote_requests WHERE id=%s AND lower(email)=%s", (int(m.group(1)), email)).fetchone() if m and email else None
        if row: return redirect(url_for("catalog.my_quote", qid=row["id"], email=email))
        flash("No encontramos una solicitud con ese código y correo.", "error")
    return render_template("catalog_tracking.html", mine=mine, code=code, found=found)


@bp.route("/seguimiento/<int:qid>")
def my_quote(qid):
    u = _soft_user(); c = _db()
    row = c.execute("SELECT * FROM quote_requests WHERE id=%s", (qid,)).fetchone()
    if not row: abort(404)
    email = request.args.get("email", "").strip().lower()
    own = (u and row["user_id"] == u["id"]) or (email and email == row["email"].lower()) or _is_staff()
    if not own: abort(404)  # no revela si existe
    events = c.execute("SELECT * FROM quote_events WHERE quote_id=%s AND (public OR %s) ORDER BY id", (qid, _is_staff())).fetchall()
    return render_template("catalog_quote.html", q=row, events=events, code=code, money=money, show_amount=row["status"] in VISIBLE_AMOUNT or _is_staff(),
                           staff_view=False)


# ------------------------------------------------------------------ panel administrativo
@bp.route("/admin")
@guard("Administrador")
def admin():
    c = _db(); q = request.args.get("q", "").strip()[:80]; args = []
    where = _search_clause(q, args, ("name", "summary", "category")) if q else "TRUE"
    items = c.execute(f"SELECT * FROM catalog_items WHERE {where} ORDER BY published DESC, sort_order, name", args).fetchall()
    return render_template("catalog_admin.html", items=items, price_label=price_label, q=q)


def _item_form(it=None):
    cats = [r["category"] for r in _db().execute("SELECT DISTINCT category FROM catalog_items WHERE category IS NOT NULL ORDER BY 1").fetchall()]
    return render_template("catalog_edit.html", it=it or {}, kinds=KINDS, modes=PRICE_MODES, cats=cats)


@bp.route("/admin/nuevo", methods=["GET", "POST"])
@bp.route("/admin/<int:iid>", methods=["GET", "POST"])
@guard("Administrador")
def admin_edit(iid=None):
    c = _db()
    it = c.execute("SELECT * FROM catalog_items WHERE id=%s", (iid,)).fetchone() if iid else None
    if iid and not it: abort(404)
    if request.method == "GET": return _item_form(it)
    f = request.form
    d = dict(kind=f.get("kind"), category=f.get("category", "").strip()[:60] or None, name=f.get("name", "").strip(), summary=f.get("summary", "").strip(),
             description=f.get("description", "").strip(), benefits=f.get("benefits", "").strip(), scope=f.get("scope", "").strip(),
             price_mode=f.get("price_mode"), price_unit=f.get("price_unit", "").strip()[:30] or None)
    err = []
    if d["kind"] not in KINDS: err.append("Tipo no válido.")
    if d["price_mode"] not in PRICE_MODES: err.append("Modalidad de precio no válida.")
    if not 3 <= len(d["name"]) <= 120: err.append("El nombre debe tener entre 3 y 120 caracteres.")
    if len(d["summary"]) > 220 or len(d["description"]) > 3000 or len(d["benefits"]) > 1500 or len(d["scope"]) > 1500: err.append("Alguno de los textos es demasiado largo.")
    price = None
    if d["price_mode"] in ("Precio fijo", "Desde"):
        try: price = int(float(f.get("price", "").replace(".", "").replace(",", ".")))
        except ValueError: price = None
        if not price or not 1 <= price <= 1_000_000_000: err.append("Indica un precio en COP mayor que cero o cambia a «Cotización».")
    try: order = int(f.get("sort_order", "100"))
    except ValueError: order = 100
    if err:
        for e in err: flash(e, "error")
        return _item_form({**d, "id": iid, "price": f.get("price"), "sort_order": order}), 400
    published = f.get("published") == "1"
    if it:
        c.execute("""UPDATE catalog_items SET kind=%s,category=%s,name=%s,summary=%s,description=%s,benefits=%s,scope=%s,price_mode=%s,price=%s,
                     price_unit=%s,published=%s,sort_order=%s,updated_by=%s,updated_at=%s WHERE id=%s""",
                  (d["kind"], d["category"], d["name"], d["summary"], d["description"], d["benefits"], d["scope"], d["price_mode"], price, d["price_unit"],
                   published, order, g.user["id"], _now(), iid))
    else:
        c.execute("""INSERT INTO catalog_items(kind,category,name,summary,description,benefits,scope,price_mode,price,price_unit,published,sort_order,
                     created_by,updated_by,created_at,updated_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                  (d["kind"], d["category"], d["name"], d["summary"], d["description"], d["benefits"], d["scope"], d["price_mode"], price, d["price_unit"],
                   published, order, g.user["id"], g.user["id"], _now(), _now()))
    c.commit(); flash("Catálogo actualizado.", "success")
    return redirect(url_for("catalog.admin"))


@bp.post("/admin/<int:iid>/publicar")
@guard("Administrador")
def admin_toggle(iid):
    c = _db()
    r = c.execute("UPDATE catalog_items SET published=NOT published, updated_by=%s, updated_at=%s WHERE id=%s RETURNING published", (g.user["id"], _now(), iid)).fetchone()
    if not r: abort(404)
    c.commit(); flash("Publicado en el catálogo." if r["published"] else "Despublicado: ya no se ve en el catálogo.", "success")
    return redirect(url_for("catalog.admin"))


# ------------------------------------------------------------------ gestión de cotizaciones (personal)
@bp.route("/cotizaciones")
@guard("Administrador", "Soporte TI")
def quotes():
    c = _db(); status = request.args.get("estado", "")
    where, args = ["1=1"], []
    if status in QUOTE_STATUSES: where.append("status=%s"); args.append(status)
    rows = c.execute(f"SELECT * FROM quote_requests WHERE {' AND '.join(where)} ORDER BY id DESC", args).fetchall()
    counts = {s: 0 for s in QUOTE_STATUSES}
    for r in c.execute("SELECT status, COUNT(*) n FROM quote_requests GROUP BY status").fetchall(): counts[r["status"]] = r["n"]
    return render_template("catalog_quotes.html", rows=rows, counts=counts, statuses=QUOTE_STATUSES, status=status, code=code)


@bp.route("/cotizaciones/<int:qid>", methods=["GET", "POST"])
@guard("Administrador", "Soporte TI")
def quote_detail(qid):
    c = _db()
    q = c.execute("SELECT * FROM quote_requests WHERE id=%s", (qid,)).fetchone()
    if not q: abort(404)
    if request.method == "POST":
        status = request.form.get("status", q["status"])
        note = request.form.get("note", "").strip()[:600]
        public = request.form.get("public") == "1"
        amount = None
        if request.form.get("quoted_amount", "").strip():
            try: amount = int(float(request.form["quoted_amount"].replace(".", "").replace(",", ".")))
            except ValueError: amount = -1
            if amount is not None and not 1 <= amount <= 1_000_000_000:
                flash("El valor cotizado debe ser un número positivo.", "error"); return redirect(url_for("catalog.quote_detail", qid=qid))
        if status not in QUOTE_STATUSES: abort(400)
        if status == "Cotización enviada" and not (amount or q["quoted_amount"]):
            flash("Para marcarla como «Cotización enviada» indica el valor cotizado.", "error"); return redirect(url_for("catalog.quote_detail", qid=qid))
        c.execute("UPDATE quote_requests SET status=%s,quoted_amount=COALESCE(%s,quoted_amount),assigned_to=%s,updated_at=%s WHERE id=%s",
                  (status, amount, g.user["id"], _now(), qid))
        if status != q["status"]:  # el cambio de estado siempre es visible; la nota solo si se marca como pública
            c.execute("INSERT INTO quote_events(quote_id,user_name,status,note,public,created_at) VALUES(%s,%s,%s,%s,TRUE,%s)",
                      (qid, g.user["name"], status, f"Estado: {status}", _now()))
        if note:
            c.execute("INSERT INTO quote_events(quote_id,user_name,status,note,public,created_at) VALUES(%s,%s,%s,%s,%s,%s)",
                      (qid, g.user["name"], status, note, public, _now()))
        if q["user_id"] and status != q["status"]:
            extras.notify(c, "cotizacion", f"Tu cotización {code(q)} ahora está: {status}", None, g.user["id"], g.user["name"], q["user_id"])
        c.commit(); flash("Solicitud actualizada.", "success")
        return redirect(url_for("catalog.quote_detail", qid=qid))
    events = c.execute("SELECT * FROM quote_events WHERE quote_id=%s ORDER BY id", (qid,)).fetchall()
    return render_template("catalog_quote.html", q=q, events=events, code=code, money=money, show_amount=True, staff_view=True, statuses=QUOTE_STATUSES)


def setup(app, db, roles_required):
    global _db, _roles
    _db, _roles = db, roles_required
    app.register_blueprint(bp)
    app.add_template_global(item_code, "item_code")
