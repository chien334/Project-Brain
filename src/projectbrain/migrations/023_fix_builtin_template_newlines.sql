-- Migration 023: Replace literal backslash-n sequences in built-in document templates with real newlines.
-- Compatible with both SQLite 3 and PostgreSQL 16 (standard_conforming_strings = on).
UPDATE document_templates
SET markdown_template = REPLACE(markdown_template, '\n', '
')
WHERE is_builtin = 1
  AND markdown_template <> REPLACE(markdown_template, '\n', '
');
