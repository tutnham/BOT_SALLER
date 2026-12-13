import os

os.environ["SHOP_BOT_TOKEN"] = "123456:TESTTOKEN"
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./shop-test.db"
os.environ["WEBHOOK_SECRET"] = "hook-secret"
os.environ["SCHEDULER_ENABLED"] = "false"
os.environ["SYNC_ON_STARTUP"] = "false"
os.environ["SHOP_STAFF_CHAT_ID"] = "-1001"
os.environ["SHOP_OWNERS_CHAT_ID"] = "-1002"
os.environ.pop("MINIAPP_URL", None)
