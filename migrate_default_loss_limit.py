import sqlite3

conn = sqlite3.connect("optionsmirror.db")
conn.execute("ALTER TABLE app_settings ADD COLUMN default_daily_loss_limit FLOAT DEFAULT 10000.0")
conn.commit()
conn.close()
print("done")
