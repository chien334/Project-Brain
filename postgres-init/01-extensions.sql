-- Enable pgvector in master database and template1 so every dynamically created
-- per-project database (`CREATE DATABASE pb_proj_*`) inherits pgvector automatically.
CREATE EXTENSION IF NOT EXISTS vector;

\c template1
CREATE EXTENSION IF NOT EXISTS vector;
