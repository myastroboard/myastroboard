from connectors.allsky_connector import AllSkyConnector
from connectors.astrodex_stream_connector import AstrodexStreamConnector
from connectors.mqtt_connector import MqttConnector
from connectors.myastrodisplay_connector import MyAstroDisplayConnector
from connectors.myastroshine_connector import MyAstroShineConnector

REGISTRY = {
    "allsky": AllSkyConnector,
    "myastroshine": MyAstroShineConnector,
    "mqtt": MqttConnector,
    "astrodex_stream": AstrodexStreamConnector,
    "myastrodisplay": MyAstroDisplayConnector,
}
