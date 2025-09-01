 CREATE EXTENSION IF NOT EXISTS "pgcrypto";

CREATE TABLE IF NOT EXISTS services (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL,
  healthcheck_endpoint text NOT NULL,
  service_url text,
  status text NOT NULL DEFAULT 'unknown',  
  last_checked timestamptz,              
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS checks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  service_id uuid NOT NULL REFERENCES services(id) ON DELETE CASCADE,
  method text NOT NULL,            
  status_code integer,             
  success boolean NOT NULL DEFAULT false,
  latency_ms double precision,
  checked_at timestamptz NOT NULL, 
  meta jsonb,                    
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS daily_status (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  service_id uuid NOT NULL REFERENCES services(id) ON DELETE CASCADE,
  day date NOT NULL,               
  percent_up double precision,     
  total_checks integer,
  status_label text NOT NULL,      
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (service_id, day)        
);

-- tabla de incidentes
CREATE TABLE IF NOT EXISTS incidents (
id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
service_id uuid REFERENCES services(id),
title text,
description text,
status text,
severity text,
reporter text,
metadata jsonb,
created_at timestamptz DEFAULT now(),
updated_at timestamptz DEFAULT now()
);


-- tabla de actualizaciones/comentarios del incidente
CREATE TABLE IF NOT EXISTS incident_updates (
id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
incident_id uuid REFERENCES incidents(id) ON DELETE CASCADE,
author text,
body text,
kind text,
created_at timestamptz DEFAULT now()
);