 CREATE EXTENSION IF NOT EXISTS "pgcrypto";

CREATE TABLE IF NOT EXISTS services (
  id uuid PRIMARY KEY,
  name text NOT NULL,
  healthcheck_endpoint text NOT NULL,
  service_url text,
  status text NOT NULL DEFAULT 'unknown',  
  last_checked timestamptz,              
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS checks (
  id uuid PRIMARY KEY,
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
  id uuid PRIMARY KEY,
  service_id uuid NOT NULL REFERENCES services(id) ON DELETE CASCADE,
  day date NOT NULL,               
  percent_up double precision,     
  total_checks integer,
  status_label text NOT NULL,      
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (service_id, day)        
);
