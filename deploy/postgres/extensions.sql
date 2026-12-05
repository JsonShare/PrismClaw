-- PrismClaw PostgreSQL extensions bootstrap.
--
-- 仅由 postgres 容器 initdb 执行（数据卷为空时一次）；表结构由应用启动时创建。
-- 应用侧 sql_runner 遇到 CREATE EXTENSION 会显式报错，不会执行本文件。

CREATE EXTENSION IF NOT EXISTS vchord       CASCADE;
CREATE EXTENSION IF NOT EXISTS pg_tokenizer CASCADE;
CREATE EXTENSION IF NOT EXISTS vchord_bm25  CASCADE;
CREATE EXTENSION IF NOT EXISTS vector       CASCADE;
