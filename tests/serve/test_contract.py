"""The same wire examples are consumed by Python and the GUI build."""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from misaka.serve.contracts import Hello, Receipt


def test_hello_contract():
    hello = Hello(
        apiMajors=[1],
        serverInstanceId="svc",
        agentVersion="0.19.31",
        capabilities=["sessions", "future.optional"],
    )
    assert hello.model_dump(by_alias=True)["apiMajors"] == [1]
    with pytest.raises(ValidationError):
        Hello.model_validate({**hello.model_dump(), "apiMajors": [0]})


@pytest.mark.parametrize("status", ["accepted", "completed", "rejected", "unknown"])
def test_receipt_states(status):
    assert Receipt(requestId="req", status=status).status == status
    with pytest.raises(ValidationError):
        Receipt(requestId="req", status="retry")


def test_checked_in_contract_is_current():
    from scripts.export_gui_contract import documents

    directory = Path(__file__).resolve().parents[2] / "contracts" / "gui" / "v1"
    for filename, expected in documents().items():
        assert (
            json.loads((directory / filename).read_text(encoding="utf-8")) == expected
        )
    schema = documents()["schema.json"]
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(documents()["examples.json"])
