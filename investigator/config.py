import os
from dotenv import load_dotenv

load_dotenv()
ADMIN_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/investigator")
RO_USER = "investigator_ro"
RO_PASSWORD = os.getenv("RO_PASSWORD", "readonly")
# "rules" runs without an LLM. Otherwise "<provider>:<model>", e.g. "groq:<model name>".
MODEL = os.getenv("MODEL", "rules")
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")
BASELINE_WEEKS = 8
MAX_ROUNDS = 2
MAX_CAUSES = 3
