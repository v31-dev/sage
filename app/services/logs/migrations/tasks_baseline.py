# 0.1.3's `logs/tasks.db`, as it created it.
TASKS_BASELINE = """
CREATE TABLE "tasklogs" ("id" INTEGER NOT NULL PRIMARY KEY, "task_id" VARCHAR(255) NOT NULL, "sub_task_id" VARCHAR(255) NOT NULL, "ts" VARCHAR(255) NOT NULL, "level" VARCHAR(255) NOT NULL, "logger" VARCHAR(255) NOT NULL, "message" TEXT NOT NULL);
CREATE INDEX "tasklogs_task_id_sub_task_id" ON "tasklogs" ("task_id", "sub_task_id");
CREATE INDEX "tasklogs_ts" ON "tasklogs" ("ts");
"""
