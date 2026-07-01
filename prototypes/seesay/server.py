"""
HTTP server that pulls frames from an MJPEG stream, describes them via OpenAI,
and pushes the descriptions to connected browsers over WebSocket.
Also accepts images via POST /upload for backward compatibility.
"""

import base64
import io
import os
import time
import threading

import cv2
from datetime import datetime
from PIL import Image

from flask import Flask, request, render_template
from flask_cors import CORS
from flask_socketio import SocketIO
from openai import OpenAI

STREAM_URL = "http://192.168.100.35:81/stream"
CAPTURE_INTERVAL = 7  # seconds between frame captures

app = Flask(__name__)
socketio = SocketIO(app)
CORS(app, resources={r"/*": {"origins": "*"}})

api_key = os.environ.get("API_KEY", None)
if api_key is None:
    assert False, "Missing API_KEY"
client = OpenAI(api_key=api_key)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/upload", methods=["POST"])
def upload_image():
    image_received_time = time.time()
    image = Image.open(io.BytesIO(request.get_data()))
    _process_and_emit(image, image_received_time)
    return "OK", 200


def _process_and_emit(image, start_time=None):
    if start_time is None:
        start_time = time.time()
    _save_image(image)
    description = _get_description_from_image(image)
    _save_description(description)
    print(f"Description: {description} (latency: {time.time() - start_time:.2f}s)")
    socketio.emit("new_description", {"message": description})


def _stream_loop():
    cap = None
    while True:
        try:
            if cap is None or not cap.isOpened():
                print(f"Connecting to stream: {STREAM_URL}")
                cap = cv2.VideoCapture(STREAM_URL)

            ret, frame = cap.read()
            if not ret:
                print("Failed to read frame, reconnecting...")
                cap.release()
                cap = None
                time.sleep(2)
                continue

            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            image = Image.fromarray(rgb)
            _process_and_emit(image)

        except cv2.error as e:
            print(f"Camera error: {e}")
            if cap:
                cap.release()
                cap = None
            time.sleep(2)
            continue

        except Exception as e:
            # OpenAI or other non-camera errors — keep the stream open
            print(f"Error: {e}")

        time.sleep(CAPTURE_INTERVAL)


def _base64_encode_image(image):
    img_buffer = io.BytesIO()
    image.save(img_buffer, format="JPEG")
    return base64.b64encode(img_buffer.getvalue()).decode("utf-8")


def _get_description_from_image(image):
    base64_image = _base64_encode_image(image)
    prompt = "Give a short description of the image and where objects are located in the image. Do not mention that this is an image. Do not mention weather or geographical location. Less text is better."
    response = client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"}},
                ],
            }
        ],
    )
    return response.choices[0].message.content


def _save_image(image):
    datestr = datetime.now().strftime("%Y-%m-%d_%H%M%S.%f")[:-3]
    image.save(fp=f"./uploaded_images/{datestr}.jpg")


def _save_description(description):
    datestr = datetime.now().strftime("%Y-%m-%d_%H%M%S.%f")[:-3]
    with open(f"./uploaded_images/{datestr}.txt", mode="w", encoding="utf-8") as f:
        f.write(description)


if __name__ == "__main__":
    if not os.path.exists("uploaded_images"):
        os.makedirs("uploaded_images")

    t = threading.Thread(target=_stream_loop, daemon=True)
    t.start()

    socketio.run(app, host="0.0.0.0", port=5000, allow_unsafe_werkzeug=True)
