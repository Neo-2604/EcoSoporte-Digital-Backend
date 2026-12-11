"""
EcoSoporte Digital · Nómina, pagos y desempeño de técnicos.

Principios (de la política del proyecto):
  * Los parámetros (meta, bono, topes, mínimos) y los salarios son versiones que un administrador PROPONE y otro
    administrador APRUEBA (dos personas distintas). Nada se aplica sin aprobación.
  * La liquidación pasa por: Pendiente de revisión → Aprobado → Pagado. Pagar solo REGISTRA el pago hecho fuera del
    sistema; la plataforma no mueve dinero y ninguna IA decide salarios ni pagos.
  * El cálculo del bono es determinista y se guarda con su detalle (fórmula, entradas y tickets) para que sea auditable.
  * Privacidad: valores en dinero solo para Administradores; Soporte TI ve desempeño sin montos; el técnico ve su propio
    desempeño y sus liquidaciones ya aprobadas o pagadas.
Referencia de partida: «EcoSoporte_Digital_Plan_Personal_Costos_Legal_Mercado.xlsx» (valores editables, sin validar
laboralmente: ver aviso en pantalla).
"""
import csv, io, json, os, re
from datetime import datetime
from functools import wraps
from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

import extras

bp = Blueprint("payroll", __name__, url_prefix="/nomina")
_db = _roles = None

PENDING, APPROVED, PAID = "Pendiente de revisión", "Aprobado", "Pagado"
SETTLEMENT_STATUSES = [PENDING, APPROVED, PAID]
PARAM_PENDING, PARAM_APPROVED, PARAM_REJECTED = "Pendiente de aprobación", "Aprobado", "Rechazado"
COMPLEXITIES = ["Básico", "Medio", "Complejo"]
OPEN_STATES = ("Abierto", "En proceso", "En espera")
SALARIED_ROLES = ("Técnico", "Soporte TI", "Administrador")

# (campo, etiqueta, tipo, mínimo, máximo, ayuda)  · los porcentajes se escriben 0–100 y se guardan como fracción
PARAM_FIELDS = [
    ("smmlv", "Salario mínimo de referencia (COP)", "int", 1, 100_000_000, "Verificar el valor vigente antes de liquidar."),
    ("transport_aid", "Auxilio de transporte (COP)", "int", 0, 10_000_000, "Aplica solo si se marca en el salario y no supera 2 SMMLV."),
    ("goal_points", "Meta mensual de puntos", "float", 0.5, 1000, "Punto ≠ ticket: se pondera la complejidad."),
    ("bonus_per_point", "Bono por punto adicional (COP)", "int", 0, 10_000_000, "Por cada punto validado sobre la meta."),
    ("max_bonus_points", "Tope de puntos bonificados por mes", "float", 0, 1000, "Limita la exposición máxima del bono."),
    ("min_quality", "Calidad mínima (%)", "pct", 0, 100, "Cierres sin reapertura posterior."),
    ("min_ans", "Cumplimiento mínimo de ANS (%)", "pct", 0, 100, "Resueltos dentro del tiempo objetivo de solución."),
    ("min_satisfaction", "Satisfacción mínima (1–5)", "float", 1, 5, "Solo se evalúa con suficientes calificaciones."),
    ("min_ratings", "Calificaciones mínimas para evaluar satisfacción", "int", 0, 1000, "Sin respuestas suficientes no se penaliza."),
    ("pts_basic", "Puntos · complejidad Básico", "float", 0.1, 10, "Consultas, instalaciones simples."),
    ("pts_medium", "Puntos · complejidad Medio", "float", 0.1, 10, "Diagnóstico con varios pasos."),
    ("pts_complex", "Puntos · complejidad Complejo", "float", 0.1, 10, "Incidente crítico o varias áreas."),
]
DEFAULT_PARAMS = dict(smmlv=1750905, transport_aid=249095, goal_points=35, bonus_per_point=10000, max_bonus_points=20,
                      min_quality=0.90, min_ans=0.85, min_satisfaction=4.0, min_ratings=3,
                      pts_basic=1, pts_medium=1.5, pts_complex=2)
LEGAL_NOTE = ("Los valores de partida vienen del documento de planeación y son editables. No constituyen asesoría laboral: "
              "un bono habitual ligado al servicio puede tener naturaleza salarial (CST art. 127). Valídalo con un asesor "
              "laboral/contador antes de aplicarlo.")


# ------------------------------------------------------------------ infraestructura
def guard(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **k):
            return _roles(*roles)(fn)(*a, **k)
        return wrapper
    return deco


def _now():
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


def _num(v, kind, lo, hi):
    """Convierte y valida un número de formulario. Devuelve (valor | None)."""
    try:
        x = float(str(v).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    if x != x or x in (float("inf"), float("-inf")) or x < lo or x > hi:
        return None
    if kind == "int":
        return int(round(x))
    if kind == "pct":
        return round(x / 100.0, 4)
    return round(x, 2)


def seed_defaults(c):
    # Propuesta inicial (documento de planeación): queda PENDIENTE; nadie cobra bono hasta que se apruebe.
    if not c.execute("SELECT 1 FROM payroll_params LIMIT 1").fetchone():
        p = DEFAULT_PARAMS
        c.execute("""INSERT INTO payroll_params(smmlv,transport_aid,goal_points,bonus_per_point,max_bonus_points,min_quality,min_ans,
                     min_satisfaction,min_ratings,pts_basic,pts_medium,pts_complex,status,notes,proposed_name,created_at)
                     VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                  (p["smmlv"], p["transport_aid"], p["goal_points"], p["bonus_per_point"], p["max_bonus_points"], p["min_quality"],
                   p["min_ans"], p["min_satisfaction"], p["min_ratings"], p["pts_basic"], p["pts_medium"], p["pts_complex"],
                   PARAM_PENDING, "Propuesta inicial del documento de planeación (editable). " + LEGAL_NOTE, "Sistema", _now()))


def audit(c, action, detail=None):
    c.execute("INSERT INTO payroll_audit(user_id,user_name,action,detail,created_at) VALUES(%s,%s,%s,%s,%s)",
              (g.user["id"], g.user["name"], action, (detail or "")[:400], _now()))


def _two_person_ok(proposer_id):
    """El aprobador debe ser otra persona que quien propuso (salvo que se desactive explícitamente)."""
    if os.environ.get("PAYROLL_ALLOW_SELF_APPROVAL") == "1":
        return True
    return proposer_id is None or proposer_id != g.user["id"]


# ------------------------------------------------------------------ periodos y datos vigentes
def valid_period(p):
    return bool(p) and re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", p) is not None


def bounds(period):
    y, m = int(period[:4]), int(period[5:7])
    start = datetime(y, m, 1)
    end = datetime(y + (m == 12), 1 if m == 12 else m + 1, 1)
    f = "%Y-%m-%d %H:%M:%S"
    return start.strftime(f), end.strftime(f)


def current_period():
    return datetime.utcnow().strftime("%Y-%m")


def active_params(c):
    return c.execute("SELECT * FROM payroll_params WHERE status=%s ORDER BY approved_at DESC, id DESC LIMIT 1", (PARAM_APPROVED,)).fetchone()


def salary_for(c, uid, period):
    end_day = bounds(period)[1][:10]
    return c.execute("""SELECT * FROM payroll_salaries WHERE user_id=%s AND status=%s AND effective_from<%s
                        ORDER BY effective_from DESC, id DESC LIMIT 1""", (uid, PARAM_APPROVED, end_day)).fetchone()


# ------------------------------------------------------------------ cálculo (determinista y transparente)
def performance(c, uid, period, params):
    """Métricas reales del técnico en el periodo. params puede ser None (se usan los valores de referencia sin bono)."""
    p = params or DEFAULT_PARAMS
    start, end = bounds(period)
    rows = c.execute("""
        SELECT t.id, t.title, t.priority, t.complexity, t.bonus_excluded, t.resolved_at, t.solution_due, t.satisfaction,
               EXISTS(SELECT 1 FROM ticket_updates u WHERE u.ticket_id=t.id AND u.created_at>t.resolved_at
                      AND u.status IN ('Abierto','En proceso','En espera')) AS reopened
        FROM tickets t WHERE t.assigned_to=%s AND t.status IN ('Resuelto','Cerrado')
              AND t.resolved_at>=%s AND t.resolved_at<%s ORDER BY t.resolved_at""", (uid, start, end)).fetchall()
    pts = {"Básico": p["pts_basic"], "Medio": p["pts_medium"], "Complejo": p["pts_complex"]}
    tickets, valid = [], []
    for r in rows:
        level = r["complexity"] if r["complexity"] in pts else "Básico"
        excluded = bool(r["bonus_excluded"])
        value = 0 if excluded else pts[level]
        on_time = None if not r["solution_due"] else (r["resolved_at"] <= r["solution_due"])
        tickets.append(dict(id=r["id"], title=r["title"], priority=r["priority"], complexity=level, excluded=excluded, points=value,
                            resolved_at=r["resolved_at"], on_time=on_time, reopened=bool(r["reopened"]), satisfaction=r["satisfaction"],
                            code=f"TCK-{r['resolved_at'][:4]}-{r['id']:04d}"))
        if not excluded:
            valid.append(tickets[-1])
    n = len(valid)
    points = round(sum(t["points"] for t in valid), 2)
    quality = (1 - sum(1 for t in valid if t["reopened"]) / n) if n else None
    due = [t for t in valid if t["on_time"] is not None]
    ans = (sum(1 for t in due if t["on_time"]) / len(due)) if due else None
    ratings = [t["satisfaction"] for t in valid if t["satisfaction"]]
    sat = (sum(ratings) / len(ratings)) if len(ratings) >= p["min_ratings"] and ratings else None
    return dict(tickets=tickets, count=n, excluded=len(tickets) - n, points=points, quality=quality, ans=ans,
                satisfaction=sat, ratings=len(ratings))


def _pct(x):
    return "sin datos" if x is None else f"{x * 100:.1f}%"


def bonus(perf, p):
    """Aplica la política. Devuelve dict con puntos bonificados, monto y las líneas explicadas."""
    goal, cap, rate = p["goal_points"], p["max_bonus_points"], p["bonus_per_point"]
    conds = [
        ("Calidad (cierres sin reapertura)", _pct(perf["quality"]), f"≥ {p['min_quality'] * 100:.1f}%",
         perf["quality"] is not None and perf["quality"] >= p["min_quality"]),
        ("Cumplimiento de ANS", _pct(perf["ans"]), f"≥ {p['min_ans'] * 100:.1f}%",
         perf["ans"] is not None and perf["ans"] >= p["min_ans"]),
    ]
    if perf["satisfaction"] is None:
        conds.append(("Satisfacción del cliente", f"sin datos suficientes ({perf['ratings']} de {p['min_ratings']} calificaciones)",
                      "no se penaliza", True))
    else:
        conds.append(("Satisfacción del cliente", f"{perf['satisfaction']:.2f} / 5", f"≥ {p['min_satisfaction']:.1f}",
                      perf["satisfaction"] >= p["min_satisfaction"]))
    extra = max(0.0, perf["points"] - goal)
    eligible = all(ok for *_, ok in conds)
    paid_pts = min(extra, cap) if eligible else 0.0
    amount = int(round(paid_pts * rate))
    lines = [
        ("Puntos validados del periodo", f"{perf['points']:g}", f"{perf['count']} tickets resueltos (se excluyen {perf['excluded']})"),
        ("Meta mensual", f"{goal:g}", "puntos"),
        ("Puntos sobre la meta", f"{extra:g}", "máx(0, validados − meta)"),
        ("Tope de puntos bonificados", f"{cap:g}", "límite mensual"),
        ("¿Cumple las condiciones?", "Sí" if eligible else "No", "calidad, ANS y satisfacción (si hay datos)"),
        ("Puntos bonificados", f"{paid_pts:g}", "mín(puntos sobre la meta, tope) si cumple; si no, 0"),
        ("Valor por punto", f"${rate:,.0f}".replace(",", "."), "COP"),
        ("Bono bruto", f"${amount:,.0f}".replace(",", "."), "puntos bonificados × valor por punto"),
    ]
    return dict(eligible=eligible, bonus_points=paid_pts, amount=amount, conditions=conds, lines=lines)


def build_settlement(c, uid, period, replace_pending=True):
    """Crea o recalcula la liquidación de un trabajador. Devuelve (id | None, mensaje de error | None)."""
    params = active_params(c)
    if not params:
        return None, "No hay parámetros aprobados. Apruébalos en Configuración antes de liquidar."
    user = c.execute("SELECT id,name,role,tech_code FROM users WHERE id=%s", (uid,)).fetchone()
    if not user or user["role"] not in SALARIED_ROLES:
        return None, "Trabajador no válido."
    sal = salary_for(c, uid, period)
    if not sal:
        return None, f"{user['name']} no tiene un salario aprobado vigente para {period}."
    existing = c.execute("SELECT id,status FROM payroll_settlements WHERE user_id=%s AND period=%s", (uid, period)).fetchone()
    if existing and existing["status"] != PENDING:
        return None, f"La liquidación de {user['name']} para {period} ya está {existing['status'].lower()} y no se puede recalcular."
    perf = performance(c, uid, period, params)
    is_tech = user["role"] == "Técnico"
    b = bonus(perf, params) if is_tech else dict(eligible=False, bonus_points=0.0, amount=0, conditions=[], lines=[])
    transport = params["transport_aid"] if sal["transport_aid"] and sal["base_salary"] <= 2 * params["smmlv"] else 0
    total = sal["base_salary"] + transport + b["amount"]
    snap = json.dumps(dict(params={k: params[k] for k in DEFAULT_PARAMS}, perf=perf, bonus=b, is_tech=is_tech), ensure_ascii=False, default=str)
    vals = (user["name"], user["tech_code"], sal["base_salary"], transport, perf["count"], perf["points"], perf["quality"],
            perf["ans"], perf["satisfaction"], b["bonus_points"], b["amount"], total, params["id"], sal["id"], snap, _now())
    if existing:
        c.execute("""UPDATE payroll_settlements SET user_name=%s,user_code=%s,base_salary=%s,transport_aid=%s,tickets_count=%s,points=%s,
                     quality=%s,ans=%s,satisfaction=%s,bonus_points=%s,bonus_amount=%s,total=%s,params_id=%s,salary_id=%s,breakdown=%s,
                     updated_at=%s WHERE id=%s""", vals + (existing["id"],))
        sid = existing["id"]
    else:
        sid = c.execute("""INSERT INTO payroll_settlements(user_id,period,user_name,user_code,base_salary,transport_aid,tickets_count,points,
                           quality,ans,satisfaction,bonus_points,bonus_amount,total,params_id,salary_id,breakdown,created_by,created_name,
                           created_at,updated_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                        (uid, period) + vals[:-1] + (g.user["id"], g.user["name"], vals[-1], vals[-1])).fetchone()["id"]
    return sid, None


# ------------------------------------------------------------------ pantallas
def _money(v):
    return "—" if v is None else "$" + f"{int(v):,}".replace(",", ".")


def _filters():
    period = request.args.get("periodo", "").strip()
    if period and not valid_period(period):
        period = ""
    tech = request.args.get("tecnico", "").strip()
    tech = int(tech) if tech.isdigit() else None
    status = request.args.get("estado", "").strip()
    return period, tech, (status if status in SETTLEMENT_STATUSES else "")


def _settlement_rows(c, period, tech, status, role, uid):
    where, args = ["1=1"], []
    if role == "Técnico":
        where += ["user_id=%s", "status IN (%s,%s)"]; args += [uid, APPROVED, PAID]
    if period: where.append("period=%s"); args.append(period)
    if tech and role != "Técnico": where.append("user_id=%s"); args.append(tech)
    if status: where.append("status=%s"); args.append(status)
    return c.execute(f"SELECT * FROM payroll_settlements WHERE {' AND '.join(where)} ORDER BY period DESC, user_name", args).fetchall()


def _team_performance(c, period, tech, role, uid):
    params = active_params(c)
    people = c.execute("SELECT id,name,tech_code,role FROM users WHERE active AND role='Técnico' ORDER BY name").fetchall()
    out = []
    for u in people:
        if role == "Técnico" and u["id"] != uid: continue
        if tech and u["id"] != tech: continue
        perf = performance(c, u["id"], period, params)
        b = bonus(perf, params) if params else None
        out.append(dict(user=u, perf=perf, bonus=b))
    return out, params


@bp.route("/")
@guard("Administrador", "Soporte TI", "Técnico")
def index():
    c, role = _db(), g.user["role"]
    period, tech, status = _filters()
    perf_period = period or current_period()
    # Soporte TI ve desempeño pero NO montos: no se consultan liquidaciones para ese rol
    rows = _settlement_rows(c, period, tech, status, role, g.user["id"]) if role in ("Administrador", "Técnico") else []
    team, params = _team_performance(c, perf_period, tech, role, g.user["id"])
    is_admin = role == "Administrador"
    stats = dict(pending=sum(1 for r in rows if r["status"] == PENDING), approved=sum(1 for r in rows if r["status"] == APPROVED),
                 paid=sum(1 for r in rows if r["status"] == PAID), total=sum(r["total"] for r in rows if r["status"] in (APPROVED, PAID)))
    technicians = c.execute("SELECT id,name,tech_code FROM users WHERE active AND role='Técnico' ORDER BY name").fetchall()
    workers = c.execute("SELECT id,name,tech_code,role FROM users WHERE active AND role IN ('Técnico','Soporte TI','Administrador') ORDER BY name").fetchall()
    periods = [r["period"] for r in c.execute("SELECT DISTINCT period FROM payroll_settlements ORDER BY period DESC LIMIT 24").fetchall()]
    return render_template("payroll.html", rows=rows, team=team, params=params, period=period, perf_period=perf_period, tech=tech,
                           status=status, stats=stats, technicians=technicians, workers=workers, periods=periods, is_admin=is_admin,
                           money=_money, statuses=SETTLEMENT_STATUSES, pct=_pct, legal_note=LEGAL_NOTE, default_period=current_period())


@bp.post("/generar")
@guard("Administrador")
def generate():
    c = _db()
    period = request.form.get("periodo", "")
    if not valid_period(period):
        flash("Periodo no válido (usa AAAA-MM).", "error"); return redirect(url_for("payroll.index"))
    uid = request.form.get("user_id", "")
    ids = [int(uid)] if uid.isdigit() else [r["id"] for r in c.execute("SELECT id FROM users WHERE active AND role IN ('Técnico','Soporte TI','Administrador')").fetchall()]
    made, errors = 0, []
    for i in ids:
        sid, err = build_settlement(c, i, period)
        if sid: made += 1; audit(c, "liquidacion_generada", f"{period} · trabajador {i}")
        elif uid.isdigit() or "ya está" not in (err or "") and "salario aprobado" not in (err or ""): errors.append(err)
    c.commit()
    if made: flash(f"Se generaron o actualizaron {made} liquidaciones de {period} (pendientes de revisión).", "success")
    elif not errors: flash("No hay trabajadores con salario aprobado para ese periodo.", "error")
    for e in errors[:3]: flash(e, "error")
    return redirect(url_for("payroll.index", periodo=period))


def _load(sid):
    c = _db()
    s = c.execute("SELECT * FROM payroll_settlements WHERE id=%s", (sid,)).fetchone()
    if not s: abort(404)
    role = g.user["role"]
    if role == "Administrador": pass
    elif role == "Técnico" and s["user_id"] == g.user["id"] and s["status"] in (APPROVED, PAID): pass
    else: abort(403)
    return s


@bp.route("/liquidacion/<int:sid>")
@guard("Administrador", "Técnico")
def settlement(sid):
    s = _load(sid)
    data = json.loads(s["breakdown"] or "{}")
    return render_template("payroll_settlement.html", s=s, data=data, money=_money, pct=_pct, complexities=COMPLEXITIES,
                           editable=g.user["role"] == "Administrador" and s["status"] == PENDING, is_admin=g.user["role"] == "Administrador",
                           can_self_approve=_two_person_ok(s["created_by"]))


@bp.post("/liquidacion/<int:sid>/<action>")
@guard("Administrador")
def settlement_action(sid, action):
    c = _db(); s = _load(sid)
    back = redirect(url_for("payroll.settlement", sid=sid))
    if action == "recalcular":
        _, err = build_settlement(c, s["user_id"], s["period"])
        if not err: audit(c, "liquidacion_recalculada", f"#{sid}")
        c.commit(); flash(err or "Liquidación recalculada con los datos actuales.", "error" if err else "success"); return back
    if action == "complejidad":
        if s["status"] != PENDING:
            flash("Solo se puede validar la complejidad mientras la liquidación está pendiente.", "error"); return back
        allowed = {t["id"] for t in json.loads(s["breakdown"])["perf"]["tickets"]}
        for tid in allowed:
            lvl = request.form.get(f"cx_{tid}", "")
            if lvl in COMPLEXITIES:
                c.execute("UPDATE tickets SET complexity=%s, bonus_excluded=%s WHERE id=%s AND assigned_to=%s",
                          (lvl, request.form.get(f"ex_{tid}") == "1", tid, s["user_id"]))
        audit(c, "complejidad_validada", f"#{sid}")
        _, err = build_settlement(c, s["user_id"], s["period"]); c.commit()
        flash(err or "Complejidad validada y bono recalculado.", "error" if err else "success"); return back
    if action == "aprobar":
        if s["status"] != PENDING: flash("La liquidación ya no está pendiente.", "error"); return back
        if not _two_person_ok(s["created_by"]):
            flash("La aprobación debe hacerla un administrador distinto a quien generó la liquidación.", "error"); return back
        c.execute("UPDATE payroll_settlements SET status=%s,approved_by=%s,approved_name=%s,approved_at=%s,updated_at=%s WHERE id=%s",
                  (APPROVED, g.user["id"], g.user["name"], _now(), _now(), sid))
        audit(c, "liquidacion_aprobada", f"#{sid} {s['period']}")
        extras.notify(c, "nomina", f"Tu liquidación de {s['period']} fue aprobada", "Consulta el detalle en Nómina y desempeño.",
                      g.user["id"], g.user["name"], s["user_id"])
        c.commit(); flash("Liquidación aprobada.", "success"); return back
    if action == "pagar":
        ref = request.form.get("payment_ref", "").strip()[:80]
        if s["status"] != APPROVED: flash("Solo se registra el pago de liquidaciones aprobadas.", "error"); return back
        if len(ref) < 3: flash("Indica la referencia del pago realizado (transferencia, comprobante…).", "error"); return back
        c.execute("UPDATE payroll_settlements SET status=%s,paid_by=%s,paid_name=%s,paid_at=%s,payment_ref=%s,updated_at=%s WHERE id=%s",
                  (PAID, g.user["id"], g.user["name"], _now(), ref, _now(), sid))
        audit(c, "pago_registrado", f"#{sid} {s['period']} ref {ref}")
        extras.notify(c, "nomina", f"Se registró el pago de tu liquidación de {s['period']}", None, g.user["id"], g.user["name"], s["user_id"])
        c.commit(); flash("Pago registrado. La plataforma no transfiere dinero: este registro deja constancia del pago hecho.", "success"); return back
    abort(404)


# ------------------------------------------------------------------ configuración (parámetros y salarios con autorización)
@bp.route("/configuracion", methods=["GET", "POST"])
@guard("Administrador")
def config():
    c = _db()
    if request.method == "POST":
        kind = request.form.get("kind")
        if kind == "params":
            vals = {}
            for key, label, t, lo, hi, _h in PARAM_FIELDS:
                v = _num(request.form.get(key), t, lo, hi)
                if v is None:
                    flash(f"«{label}» debe ser un número entre {lo:g} y {hi:g}.", "error"); return redirect(url_for("payroll.config"))
                vals[key] = v
            cols = ",".join(vals)
            c.execute(f"INSERT INTO payroll_params({cols},status,notes,proposed_by,proposed_name,created_at) VALUES({','.join(['%s'] * len(vals))},%s,%s,%s,%s,%s)",
                      tuple(vals.values()) + (PARAM_PENDING, request.form.get("notes", "").strip()[:300], g.user["id"], g.user["name"], _now()))
            audit(c, "parametros_propuestos", request.form.get("notes", "")[:200]); c.commit()
            flash("Nueva versión de parámetros propuesta. Otro administrador debe aprobarla.", "success")
        elif kind == "salary":
            uid = request.form.get("user_id", "")
            u = c.execute("SELECT id,name FROM users WHERE id=%s AND active AND role IN ('Técnico','Soporte TI','Administrador')", (int(uid),)).fetchone() if uid.isdigit() else None
            base = _num(request.form.get("base_salary"), "int", 1, 200_000_000)
            eff = request.form.get("effective_from", "")
            try: datetime.strptime(eff, "%Y-%m-%d")
            except ValueError: eff = ""
            if not u or base is None or not eff:
                flash("Revisa el trabajador, el salario (número positivo) y la fecha de vigencia.", "error")
            else:
                c.execute("""INSERT INTO payroll_salaries(user_id,user_name,base_salary,transport_aid,effective_from,notes,proposed_by,proposed_name,created_at)
                             VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                          (u["id"], u["name"], base, request.form.get("transport") == "1", eff, request.form.get("notes", "").strip()[:300],
                           g.user["id"], g.user["name"], _now()))
                audit(c, "salario_propuesto", f"{u['name']} desde {eff}"); c.commit()
                flash("Salario propuesto. Otro administrador debe aprobarlo antes de usarse.", "success")
        return redirect(url_for("payroll.config"))
    params = c.execute("SELECT * FROM payroll_params ORDER BY id DESC LIMIT 12").fetchall()
    salaries = c.execute("SELECT * FROM payroll_salaries ORDER BY id DESC LIMIT 60").fetchall()
    workers = c.execute("SELECT id,name,tech_code,role FROM users WHERE active AND role IN ('Técnico','Soporte TI','Administrador') ORDER BY name").fetchall()
    log = c.execute("SELECT * FROM payroll_audit ORDER BY id DESC LIMIT 25").fetchall()
    base = active_params(c) or (params[0] if params else DEFAULT_PARAMS)
    return render_template("payroll_config.html", fields=PARAM_FIELDS, params=params, salaries=salaries, workers=workers, log=log,
                           base=base, active=active_params(c), money=_money, legal_note=LEGAL_NOTE, current=g.user["id"],
                           ok_self=os.environ.get("PAYROLL_ALLOW_SELF_APPROVAL") == "1")


@bp.post("/configuracion/<kind>/<int:rid>/<action>")
@guard("Administrador")
def config_action(kind, rid, action):
    c = _db()
    table = {"params": "payroll_params", "salary": "payroll_salaries"}.get(kind)
    if not table or action not in ("aprobar", "rechazar"): abort(404)
    r = c.execute(f"SELECT * FROM {table} WHERE id=%s", (rid,)).fetchone()
    if not r: abort(404)
    if r["status"] != PARAM_PENDING: flash("Ese registro ya fue resuelto.", "error")
    elif not _two_person_ok(r["proposed_by"]): flash("Debe aprobarlo un administrador distinto al que lo propuso.", "error")
    else:
        new = PARAM_APPROVED if action == "aprobar" else PARAM_REJECTED
        c.execute(f"UPDATE {table} SET status=%s,approved_by=%s,approved_name=%s,approved_at=%s WHERE id=%s", (new, g.user["id"], g.user["name"], _now(), rid))
        audit(c, f"{kind}_{new.lower()}", f"#{rid}"); c.commit()
        flash("Aprobado: se usará en las próximas liquidaciones." if new == PARAM_APPROVED else "Propuesta rechazada.", "success")
    return redirect(url_for("payroll.config"))


@bp.post("/configuracion/masivo/<accion>")
@guard("Administrador")
def bulk_action(accion):
    """Vincula a todo el personal activo (propone salario) o autoriza en bloque lo pendiente.
    Respeta la regla de dos personas salvo que PAYROLL_ALLOW_SELF_APPROVAL=1 esté activa de forma explícita."""
    c = _db()
    if accion == "vincular":
        params = active_params(c) or c.execute("SELECT * FROM payroll_params ORDER BY id DESC LIMIT 1").fetchone()
        base = params["smmlv"] if params else DEFAULT_PARAMS["smmlv"]
        eff = datetime.utcnow().strftime("%Y-%m-01")
        made = 0
        for u in c.execute("SELECT id,name FROM users WHERE active AND role IN ('Técnico','Soporte TI','Administrador') ORDER BY id").fetchall():
            if c.execute("SELECT 1 FROM payroll_salaries WHERE user_id=%s AND status<>%s LIMIT 1", (u["id"], PARAM_REJECTED)).fetchone():
                continue
            c.execute("""INSERT INTO payroll_salaries(user_id,user_name,base_salary,transport_aid,effective_from,notes,proposed_by,proposed_name,created_at)
                         VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                      (u["id"], u["name"], base, True, eff, "Vinculación masiva con salario de referencia (1 SMMLV). Ajustar al valor real acordado.",
                       g.user["id"], g.user["name"], _now()))
            made += 1
        audit(c, "vinculacion_masiva", f"{made} trabajadores con salario propuesto"); c.commit()
        flash(f"Se vincularon {made} trabajadores con salario de referencia (pendiente de autorización)." if made
              else "Todos los trabajadores activos ya tienen salario registrado.", "success" if made else "error")
    elif accion == "autorizar":
        done = skipped = 0
        last = c.execute("SELECT id FROM payroll_params WHERE status=%s ORDER BY id DESC LIMIT 1", (PARAM_PENDING,)).fetchone()
        rows = ([("payroll_params", last["id"])] if last else []) + \
               [("payroll_salaries", r["id"]) for r in c.execute("SELECT id FROM payroll_salaries WHERE status=%s", (PARAM_PENDING,)).fetchall()]
        for table, rid in rows:
            r = c.execute(f"SELECT proposed_by FROM {table} WHERE id=%s", (rid,)).fetchone()
            if not _two_person_ok(r["proposed_by"]): skipped += 1; continue
            c.execute(f"UPDATE {table} SET status=%s,approved_by=%s,approved_name=%s,approved_at=%s WHERE id=%s",
                      (PARAM_APPROVED, g.user["id"], g.user["name"], _now(), rid))
            done += 1
        audit(c, "autorizacion_masiva", f"{done} aprobados, {skipped} omitidos por regla de dos personas"); c.commit()
        flash(f"Autorizados {done} registros." + (f" {skipped} los propuso usted y los debe aprobar otro administrador." if skipped else ""),
              "success" if done else "error")
    else:
        abort(404)
    return redirect(url_for("payroll.config"))


# ------------------------------------------------------------------ exportación
def _safe(v):
    """Evita inyección de fórmulas al abrir en Excel."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


@bp.route("/exportar.<fmt>")
@guard("Administrador")
def export(fmt):
    if fmt not in ("csv", "xlsx"): abort(404)
    c = _db(); period, tech, status = _filters()
    rows = _settlement_rows(c, period, tech, status, "Administrador", g.user["id"])
    head = ["Periodo", "Trabajador", "ID", "Salario base", "Auxilio de transporte", "Tickets validados", "Puntos", "Calidad %", "ANS %",
            "Satisfacción", "Puntos bonificados", "Bono", "Total", "Estado", "Aprobado por", "Fecha aprobación (UTC)", "Pagado por",
            "Fecha de pago (UTC)", "Referencia de pago"]
    def line(r):
        return [r["period"], r["user_name"], r["user_code"] or "", r["base_salary"], r["transport_aid"], r["tickets_count"], r["points"],
                None if r["quality"] is None else round(r["quality"] * 100, 1), None if r["ans"] is None else round(r["ans"] * 100, 1),
                None if r["satisfaction"] is None else round(r["satisfaction"], 2), r["bonus_points"], r["bonus_amount"], r["total"], r["status"],
                r["approved_name"] or "", r["approved_at"] or "", r["paid_name"] or "", r["paid_at"] or "", r["payment_ref"] or ""]
    if not rows:
        flash("No hay liquidaciones para exportar. Genera las liquidaciones del periodo primero (requiere parámetros y salarios autorizados).", "error")
        return redirect(url_for("payroll.index", periodo=period or ""))
    audit(c, "exportacion", f"{fmt} · {len(rows)} filas"); c.commit()
    name = f"nomina_{period or 'todos'}.{fmt}"
    if fmt == "csv":
        buf = io.StringIO(); w = csv.writer(buf); w.writerow(head)
        for r in rows: w.writerow([_safe(x) if x is not None else "" for x in line(r)])
        return Response("﻿" + buf.getvalue(), mimetype="text/csv; charset=utf-8", headers={"Content-Disposition": f"attachment; filename={name}"})
    from openpyxl import Workbook
    wb = Workbook(); ws = wb.active; ws.title = "Liquidaciones"; ws.append(head)
    for r in rows: ws.append([_safe(x) for x in line(r)])
    for col in "ABCDEFGHIJKLMNOPQRS": ws.column_dimensions[col].width = 18
    out = io.BytesIO(); wb.save(out)
    return Response(out.getvalue(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


# ------------------------------------------------------------------ calificación del cliente (alimenta la satisfacción)
def rate_ticket(tid):
    c = _db()
    from app import login_required  # importación tardía: evita dependencia circular al cargar
    @login_required
    def inner():
        t = c.execute("SELECT id,created_by,status,satisfaction FROM tickets WHERE id=%s", (tid,)).fetchone()
        if not t: abort(404)
        if t["created_by"] != g.user["id"]: abort(403)
        try: score = int(request.form.get("score", ""))
        except ValueError: score = 0
        if t["status"] not in ("Resuelto", "Cerrado"): flash("Podrás calificar cuando el ticket esté resuelto.", "error")
        elif t["satisfaction"]: flash("Este ticket ya fue calificado.", "error")
        elif not 1 <= score <= 5: flash("Elige una calificación de 1 a 5.", "error")
        else:
            c.execute("UPDATE tickets SET satisfaction=%s WHERE id=%s", (score, tid)); c.commit()
            flash("¡Gracias por calificar la atención!", "success")
        return redirect(url_for("ticket_detail", ticket_id=tid))
    return inner()


def setup(app, db, roles_required):
    global _db, _roles
    _db, _roles = db, roles_required
    app.register_blueprint(bp)
    app.add_url_rule("/tickets/<int:tid>/calificar", "rate_ticket", rate_ticket, methods=["POST"])
    app.add_template_filter(lambda v: _money(v), "cop")
