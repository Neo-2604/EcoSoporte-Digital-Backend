-- Nombres de respaldo para preservar el historial al eliminar cuentas.
UPDATE tickets t SET creator_name = u.name
FROM users u WHERE u.id = t.created_by AND t.creator_name IS NULL;
UPDATE ticket_updates tu SET user_name = u.name
FROM users u WHERE u.id = tu.user_id AND tu.user_name IS NULL;

-- Filtros de clientes y técnicos e historial cronológico.
CREATE INDEX IF NOT EXISTS idx_tickets_company_created ON tickets(company_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tickets_assigned_created ON tickets(assigned_to, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ticket_updates_history ON ticket_updates(ticket_id, created_at);
CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id);
CREATE INDEX IF NOT EXISTS idx_remote_events_session ON remote_events(session_id);
CREATE INDEX IF NOT EXISTS idx_remote_sessions_host ON remote_sessions(host_id);
CREATE INDEX IF NOT EXISTS idx_remote_sessions_ticket ON remote_sessions(ticket_id);
CREATE INDEX IF NOT EXISTS idx_quote_events_quote ON quote_events(quote_id, id);
CREATE INDEX IF NOT EXISTS idx_notifications_target ON notifications(target_user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_payroll_salaries_lookup ON payroll_salaries(user_id, status, effective_from);
