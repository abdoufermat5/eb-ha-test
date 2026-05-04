from flask import Flask, jsonify
import socket
import os
import time

application = Flask(__name__)

VERSION = os.environ.get("APP_VERSION", "v1.0.0")
START_TIME = time.time()

@application.route("/")
def home():
    return jsonify({
        "message": "Hello from Beanstalk HA",
        "version": VERSION,
        "hostname": socket.gethostname(),
        "uptime_seconds": int(time.time() - START_TIME)
    })

@application.route("/health")
def health():
    return jsonify({"status": "ok", "version": VERSION}), 200

@application.route("/version")
def version():
    return jsonify({"version": VERSION})

if __name__ == "__main__":
    application.run(host="0.0.0.0", port=8000)
