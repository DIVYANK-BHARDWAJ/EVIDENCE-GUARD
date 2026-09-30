FROM python:3.10-slim

WORKDIR /app

# Install system dependencies (ffmpeg is needed for video chunking)
RUN apt-get update && apt-get install -y ffmpeg libsm6 libxext6 && rm -rf /var/lib/apt/lists/*

# Install python dependencies. facenet-pytorch is installed without its
# dependency list so a rebuild cannot upgrade the pinned torch stack.
COPY requirements.txt .
COPY scripts/install_chumpy.py /tmp/install_chumpy.py
RUN grep -v -E '^facenet-pytorch' requirements.txt > /tmp/requirements-base.txt \
    && python -m ensurepip \
    && python -m pip install --upgrade pip setuptools wheel \
    && pip install --no-cache-dir -r /tmp/requirements-base.txt \
    && python /tmp/install_chumpy.py \
    && pip install --no-cache-dir --no-deps "facenet-pytorch==2.6.0" \
    && pip install --no-cache-dir "protobuf==4.25.8" \
    && pip install --no-cache-dir --no-deps "mediapipe==0.10.21"

# Copy application code
COPY . .
