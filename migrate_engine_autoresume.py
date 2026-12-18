import sqlite3

conn = sqlite3.connect("optionsmirror.db")
conn.execute("ALTER TABLE app_settings ADD COLUMN engine_should_run BOOLEAN DEFAULT 0")
conn.execute("ALTER TABLE app_settings ADD COLUMN engine_mode VARCHAR DEFAULT 'feed'")
conn.commit()
conn.close()
print("done")
