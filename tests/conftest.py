import os
import subprocess

import pytest
from dotenv import load_dotenv

from app.identity import USERS

load_dotenv()


@pytest.fixture(scope="session")
def api_url() -> str:
    return "http://127.0.0.1:" + os.getenv("API_PORT", "8000") + "/api/v1"


@pytest.fixture(scope="session")
def mcp_url() -> str:
    return "http://127.0.0.1:" + os.getenv("MCP_PORT", "8001") + "/mcp"


@pytest.fixture(scope="session")
def agent_url() -> str:
    return "http://127.0.0.1:" + os.getenv("AGENT_PORT", "8002") + "/api/v1"


def token(name: str) -> dict[str, str]:
    credential = subprocess.check_output(
        ["docker", "compose", "run", "--rm", "-T", "--no-deps", "bootstrap", "token", name],
        text=True,
    ).strip()
    return {"Authorization": "Bearer " + credential}


@pytest.fixture(scope="session")
def headers() -> dict[str, str]:
    return token("Alice")


@pytest.fixture(scope="session")
def other_headers() -> dict[str, str]:
    return token("Sam")


@pytest.fixture(scope="session")
def organizer_headers() -> dict[str, str]:
    # Keep cross-interface edits independent of Alice's demo traffic.
    return token("Rahul")


@pytest.fixture(scope="session")
def user_ids() -> dict[str, str]:
    return {name: str(uid) for name, uid in USERS.items()}
