"""Consultas de tickets en Flask y orientación técnica independiente con Ollama."""
import os
import re

import requests
from flask import g, jsonify, render_template, request, url_for


def tickets(db, user, number, year, code):
    where, params = [], []
    if user["role"] == "Usuario" and user["company_id"]:
        where.append("company_id=%s")
        params.append(user["company_id"])
    elif user["role"] == "Técnico":
        where.append("assigned_to=%s")
        params.append(user["id"])
    elif user["role"] not in ("Administrador", "Soporte TI"):
        return []
    if number is not None:
        where.append("id=%s")
        params.append(number)
    sql = "SELECT id,created_at,status,priority FROM tickets"
    if where:
        sql += " WHERE " + " AND ".join(where)
    rows = db().execute(sql + " ORDER BY updated_at DESC, id DESC LIMIT 5", tuple(params)).fetchall()
    result = []
    for row in rows:
        label = code(row["id"], row["created_at"])
        if not year or label.startswith(f"TCK-{year}-"):
            result.append(dict(code=label, status=row["status"], priority=row["priority"],
                               href=url_for("ticket_detail", ticket_id=row["id"])))
    return result


def advise(question):
    host = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    payload = {
        "model": os.getenv("OLLAMA_MODEL", "qwen2.5:3b"), "stream": False,
        "options": {"num_predict": 350, "temperature": 0.2},
        "messages": [
            {"role": "system", "content": (
                "Eres EcoIA, asistente de EcoSoporte Digital. Responde en español solo sobre "
                "soporte informático. Propón pasos breves, seguros y reversibles. "
                "Nunca pidas secretos. No tienes acceso a cuentas, tickets ni equipos. "
                "No inventes datos ni acciones realizadas. Si hay riesgo, deriva al técnico.")},
            {"role": "user", "content": question}
        ]}
    response = requests.post(host + "/api/chat", json=payload, timeout=(3, 22),
                             allow_redirects=False)
    response.raise_for_status()
    answer = response.json()["message"]["content"]
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("Respuesta vacía")
    return answer.strip()


def setup(app, db, login_required, ticket_code):
    @app.get("/ecoia")
    @login_required
    def ecoia_home():
        return render_template("ecoia.html")

    @app.post("/ecoia/consulta")
    @login_required
    def ecoia_query():
        if request.content_length and request.content_length > 12000:
            return jsonify(answer="Mensaje demasiado largo."), 413
        data = request.get_json(silent=True)
        q = data.get("message") if isinstance(data, dict) else None
        if not isinstance(q, str) or not 1 <= len(q.strip()) <= 1200:
            return jsonify(answer="Escribe entre 1 y 1200 caracteres."), 400
        q = q.strip()
        match = re.search(r"(?i)(?:TCK-(\d{4})-|ticket\s*#?\s*|#)(\d{1,10})\b", q)
        if match or re.search(r"(?i)\b(?:tickets?|tck|solicitud(?:es)?|incidencias?)\b", q):
            if not match and re.search(r"\d", q):
                return jsonify(answer="Escribe el código completo del ticket o su número con #.")
            rows = tickets(db, g.user, int(match[2]) if match else None,
                           match[1] if match else None, ticket_code)
            title = "Estado actual" if match else "Últimos tickets a los que tienes acceso"
            return jsonify(answer=title if rows else "No hay tickets disponibles para esta consulta.",
                           tickets=rows)
        try:
            return jsonify(answer=advise(q), source="Ollama")
        except (requests.RequestException, KeyError, ValueError, TypeError):
            return jsonify(answer="El modelo local no está disponible. Puedes consultar tus tickets "
                                  "o abrir una solicitud de soporte."), 503
