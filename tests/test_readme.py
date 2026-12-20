"""The README quickstart is executed verbatim (ticket #13): docs
that cannot drift from the implementation."""
import re
from pathlib import Path

from fastapi.testclient import TestClient

README = Path(__file__).parent.parent / "README.md"


def test_readme_quickstart_runs() -> None:
    blocks = re.findall(r"```python\n(.*?)```", README.read_text(),
                        flags=re.S)
    assert blocks, "README must contain a python quickstart"
    namespace: dict = {}
    exec(compile(blocks[0], "README.md quickstart", "exec"), namespace)
    app = namespace["app"]
    client = TestClient(app)
    r = client.get("/greetings/Zozi")
    assert r.json() == {"message": "Hello, Zozi!"}
    r = client.post("/greetings/shout/Zozi")
    assert r.json() == {"message": "HELLO, ZOZI!"}
    op = client.get("/openapi.json").json()
    assert (op["paths"]["/greetings/{name}"]["get"]["operationId"]
            == "GreetingsController_greet")
