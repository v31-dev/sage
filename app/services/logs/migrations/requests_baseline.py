# 0.1.3's `logs/requests.db`, as it created it.
REQUESTS_BASELINE = """
CREATE TABLE "requests" ("id" INTEGER NOT NULL PRIMARY KEY, "ts" VARCHAR(255) NOT NULL, "worker" VARCHAR(255) NOT NULL, "host" VARCHAR(255) NOT NULL, "method" VARCHAR(255) NOT NULL, "path" TEXT NOT NULL, "status" INTEGER NOT NULL, "duration_ms" REAL NOT NULL, "router" VARCHAR(255) NOT NULL, "service" VARCHAR(255) NOT NULL, "client" VARCHAR(255) NOT NULL, "size" INTEGER NOT NULL);
CREATE INDEX "requests_ts" ON "requests" ("ts");
"""
