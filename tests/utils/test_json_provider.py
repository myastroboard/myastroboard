"""Tests for utils.json_provider - the JSON the application accepts and answers."""

import json
import math

import pytest
from flask import Flask, jsonify, request

from utils.json_provider import PlainJSONProvider


@pytest.fixture
def client():
    """A small application with the provider and two routes."""
    application = Flask(__name__)
    application.json = PlainJSONProvider(application)

    @application.route('/echo', methods=['POST'])
    def echo():
        return jsonify(request.get_json())

    @application.route('/odd')
    def odd():
        return jsonify({'value': math.nan, 'name': 'M 31', 'list': [math.inf]})

    return application.test_client()


def test_answer_is_always_json_a_browser_reads(client):
    """A number that is not finite is answered as null, the other fields are kept."""

    def refuse(name):
        raise AssertionError(f'{name} in the answer')

    body = client.get('/odd').get_data(as_text=True)
    assert json.loads(body, parse_constant=refuse) == {'value': None, 'name': 'M 31', 'list': [None]}


def test_usual_body_goes_through(client):
    """Ordinary JSON is read and answered unchanged."""
    value = {'name': 'M 31', 'frames': 60, 'ratio': 0.5, 'tags': ['a', None, True]}
    assert client.post('/echo', json=value).get_json() == value


@pytest.mark.parametrize('body', ['{"rating": NaN}', '{"rating": 1e999}', '[' * 100 + ']' * 100, '9' * 400])
def test_body_that_is_not_plain_json_is_refused(client, body):
    """The client gets a 400, as for any other malformed body."""
    assert client.post('/echo', data=body, content_type='application/json').status_code == 400


def test_application_uses_the_provider():
    """The real application answers through it."""
    from app import app

    assert isinstance(app.json, PlainJSONProvider)
