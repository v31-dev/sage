# 0.1.3's application shard (`logs/<project>-<app>.db`), as it created one; the full-text index makes its own tables.
APPLICATION_BASELINE = """
CREATE TABLE "containerlogs" ("id" INTEGER NOT NULL PRIMARY KEY, "hostname" VARCHAR(255) NOT NULL, "ts" VARCHAR(255) NOT NULL, "stream" VARCHAR(255) NOT NULL, "message" TEXT NOT NULL);
CREATE VIRTUAL TABLE "containerlogsindex" USING fts5 ("message", content="containerlogs", content_rowid=id, tokenize="trigram");
CREATE INDEX "containerlogs_ts" ON "containerlogs" ("ts");
CREATE TRIGGER containerlogs_ad
      AFTER DELETE ON containerlogs BEGIN
        INSERT INTO containerlogsindex(containerlogsindex, rowid, message) VALUES('delete', old.id, old.message);
      END;
CREATE TRIGGER containerlogs_ai
      AFTER INSERT ON containerlogs BEGIN
        INSERT INTO containerlogsindex(rowid, message) VALUES (new.id, new.message);
      END;
"""
