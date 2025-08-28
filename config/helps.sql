CREATE INDEX IF NOT EXISTS idx_checks_service_checked_at ON checks(service_id, checked_at);
CREATE INDEX IF NOT EXISTS idx_checks_checked_at ON checks(checked_at);
CREATE INDEX IF NOT EXISTS idx_daily_status_service_day ON daily_status(service_id, day);

-- función que actualiza last_checked y, opcionalmente, status según el último check
CREATE OR REPLACE FUNCTION fn_update_service_on_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  UPDATE services
  SET last_checked = NEW.checked_at,
      status = CASE
        WHEN NEW.success = true THEN 'online'
        WHEN NEW.success = false AND NEW.status_code IS NULL THEN 'offline'
        WHEN NEW.success = false AND NEW.status_code >= 500 THEN 'degraded'
        ELSE 'offline'
      END
  WHERE id = NEW.service_id;
  RETURN NEW;
END;
$$;

CREATE TRIGGER trg_update_service_on_check
AFTER INSERT ON checks
FOR EACH ROW
EXECUTE FUNCTION fn_update_service_on_check();

-- Función que purga checks con checked_at > 2 días
CREATE OR REPLACE FUNCTION fn_purge_checks_older_than_2_days()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  DELETE FROM checks
  WHERE checked_at < now() - interval '2 days';
  RETURN NULL; -- para triggers de nivel STATEMENT se devuelve NULL
END;
$$;

-- Trigger de nivel STATEMENT (se ejecuta una vez por sentencia)
CREATE TRIGGER trg_purge_checks_after_insert_or_update
AFTER INSERT OR UPDATE ON checks
FOR EACH STATEMENT
EXECUTE FUNCTION fn_purge_checks_older_than_2_days();

