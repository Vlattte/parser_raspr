-- Старые заявки сохраняют NULL до определения типа по исходному файлу.
ALTER TABLE parser_meta.requests
    ADD COLUMN IF NOT EXISTS rasp_type text CHECK (rasp_type IN ('sem', 'exam'));
