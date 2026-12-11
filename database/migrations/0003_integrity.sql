-- Las referencias nuevas deben ser válidas. Si hay referencias históricas
-- huérfanas, conservarlas y dejar pendiente únicamente la validación retroactiva.
ALTER TABLE leads ADD CONSTRAINT leads_chat_session_fk
    FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE SET NULL NOT VALID;
ALTER TABLE quote_requests ADD CONSTRAINT quotes_item_fk
    FOREIGN KEY (item_id) REFERENCES catalog_items(id) ON DELETE SET NULL NOT VALID;
ALTER TABLE quote_requests ADD CONSTRAINT quotes_user_fk
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL NOT VALID;
ALTER TABLE payroll_settlements ADD CONSTRAINT settlements_params_fk
    FOREIGN KEY (params_id) REFERENCES payroll_params(id) NOT VALID;
ALTER TABLE payroll_settlements ADD CONSTRAINT settlements_salary_fk
    FOREIGN KEY (salary_id) REFERENCES payroll_salaries(id) NOT VALID;
ALTER TABLE push_tokens ADD CONSTRAINT push_tokens_user_fk
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE NOT VALID;
ALTER TABLE notif_state ADD CONSTRAINT notif_state_user_fk
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE NOT VALID;

-- Las instalaciones limpias quedan con todas las restricciones validadas.
DO $$
DECLARE
    constraint_record RECORD;
BEGIN
    FOR constraint_record IN
        SELECT conrelid::regclass AS table_name, conname
        FROM pg_constraint
        WHERE connamespace = current_schema()::regnamespace
          AND conname IN ('leads_chat_session_fk', 'quotes_item_fk', 'quotes_user_fk',
                          'settlements_params_fk', 'settlements_salary_fk',
                          'push_tokens_user_fk', 'notif_state_user_fk')
    LOOP
        BEGIN
            EXECUTE format('ALTER TABLE %s VALIDATE CONSTRAINT %I',
                           constraint_record.table_name, constraint_record.conname);
        EXCEPTION WHEN foreign_key_violation THEN
            CONTINUE;
        END;
    END LOOP;
END $$;
