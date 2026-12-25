import json

import index


def test_handler_responds():
    response = index.handler({}, None)

    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == "Hello World"
