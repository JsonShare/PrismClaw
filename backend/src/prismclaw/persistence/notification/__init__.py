"""PostgreSQL-backed notification persistence store.

表结构见 ``deploy/postgres/sql/init_postgres.sql``（``pc_notifications`` /
``pc_notification_reads``）。公告内容与已读状态都在库里，多实例部署下
任意 worker 读到的未读数一致。
"""
