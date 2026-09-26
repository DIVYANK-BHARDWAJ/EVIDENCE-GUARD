"""End-to-end video-search smoke test WITHOUT Docker.

Proves the ingest -> index -> search pipeline works on a real video using the
project's real code paths, substituting the heavy services with in-process
equivalents:

  * metadata DB  -> in-memory SQLite (Postgres-only column types shimmed)
  * vector store -> in-memory Qdrant (QdrantClient(location=":memory:"))
  * frame sampler-> the real workers.gpu_preprocessor.GpuPreprocessor (CPU path)
  * embeddings   -> the real openai/clip-vit-base-patch32 image encoder
  * search       -> the real core.search.search_segments

It generates a red/green/blue test clip with ffmpeg (or accepts --video),
ingests it exactly as the Celery worker would (decode -> sample -> CLIP embed ->
upsert), then runs natural-language colour queries and asserts each one's top hit
lands in that colour's time window. Object detection (YOLO) and audio (Whisper)
are out of scope here — this verifies the visual retrieval core.

Run:  PYTHONPATH=. .venv/bin/python scripts/e2e_smoke.py
Exit code 0 = pipeline verified.
"""
import argparse
import os
import subprocess
import sys
import tempfile
import uuid

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

# Scene layout of the generated clip: (colour, start_sec, end_sec)
SCENES = [("red", 0.0, 2.0), ("green", 2.0, 4.0), ("blue", 4.0, 6.0)]


def generate_test_video(path: str) -> None:
    """Make a 6s clip: 2s red, 2s green, 2s blue, at 5 fps, with speech audio."""
    inputs = []
    a_inputs = []
    tmpdir = tempfile.mkdtemp()
    for i, (colour, _, _) in enumerate(SCENES):
        inputs += ["-f", "lavfi", "-i", f"color=c={colour}:s=224x224:d=2:r=5"]
        audio_aiff = os.path.join(tmpdir, f"{colour}.aiff")
        audio_wav = os.path.join(tmpdir, f"{colour}.wav")
        # Generate speech on Mac
        subprocess.run(["say", "-v", "Alex", "-o", audio_aiff, f"Look at the {colour} screen"], check=False)
        if os.path.exists(audio_aiff):
            subprocess.run(["ffmpeg", "-y", "-i", audio_aiff, "-af", "apad=pad_dur=2", "-t", "2", audio_wav], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono", "-t", "2", audio_wav], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        a_inputs += ["-i", audio_wav]

    filt = "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v];[3:a][4:a][5:a]concat=n=3:v=0:a=1[a]"
    all_inputs = inputs + a_inputs
    subprocess.run(
        ["ffmpeg", "-y", *all_inputs, "-filter_complex", filt, "-map", "[v]", "-map", "[a]",
         "-pix_fmt", "yuv420p", path],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def setup_db():
    """In-memory SQLite with the same Postgres-type shims the test suite uses."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.ext.compiler import compiles
    from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY, TSVECTOR
    from common.models import Base

    @compiles(TSVECTOR, "sqlite")
    def _tsvector(el, comp, **kw):  # noqa
        return "TEXT"

    @compiles(PG_ARRAY, "sqlite")
    def _array(el, comp, **kw):  # noqa
        return "TEXT"

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def ingest(video_path, video_id, camera_id, qdrant, clip_model, yolo_model, whisper_model, db):
    """Run the real worker ingest loop: sample frames -> CLIP embed -> upsert."""
    import torch
    from qdrant_client.models import Distance, VectorParams, PointStruct
    from workers.gpu_preprocessor import GpuPreprocessor
    from common.models import DetectedObject, AudioTranscript

    # Run whisper manually
    try:
        audio_path = os.path.join(os.path.dirname(video_path), f"audio_{video_id}.wav")
        subprocess.run(
            ["ffmpeg", "-i", video_path, "-q:a", "0", "-map", "a", audio_path, "-y"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True
        )
        res = whisper_model.transcribe(audio_path)
        for segment in res.get("segments", []):
            transcript = AudioTranscript(
                video_id=video_id,
                start_time=segment["start"],
                end_time=segment["end"],
                text=segment["text"].strip()
            )
            db.add(transcript)
        db.commit()
    except Exception as e:
        print("Whisper extraction failed:", e)

    preprocessor = GpuPreprocessor(target_fps=1)
    points = []
    for clip_tensor, yolo_tensor, timestamp in preprocessor.process_video(video_path):
        # --- YOLO ---
        if yolo_model:
            results = yolo_model(yolo_tensor, verbose=False)
            for result in results:
                for box in result.boxes:
                    label = result.names[int(box.cls[0])]
                    conf = float(box.conf[0])
                    if conf > 0.3:
                        obj = DetectedObject(video_id=video_id, timestamp=timestamp, label=label, confidence=conf)
                        db.add(obj)

        with torch.no_grad():
            feats = clip_model.get_image_features(pixel_values=clip_tensor)
        feats = feats / feats.norm(dim=-1, keepdim=True)
        embedding = feats.cpu().numpy()[0].tolist()
        points.append(PointStruct(
            id=str(uuid.uuid4()),
            vector=embedding,
            payload={"video_id": video_id, "camera_id": camera_id, "timestamp": timestamp},
        ))
    db.commit()
    dim = len(points[0].vector)
    qdrant.create_collection(
        "video_frames", vectors_config=VectorParams(size=dim, distance=Distance.COSINE))
    qdrant.upsert("video_frames", points=points)
    return len(points)


def scene_for(ts):
    for colour, start, end in SCENES:
        if start <= ts < end:
            return colour
    return "?"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", help="Use an existing video instead of a generated clip")
    args = ap.parse_args()

    from qdrant_client import QdrantClient
    from transformers import CLIPModel
    from core.search import search_segments
    from ultralytics import YOLO
    import whisper
    from common.models import DetectedObject, AudioTranscript
    import ssl
    ssl._create_default_https_context = ssl._create_unverified_context

    tmpdir = tempfile.mkdtemp()
    video = args.video
    if not video:
        video = os.path.join(tmpdir, "rgb.mp4")
        print("Generating red/green/blue test clip with ffmpeg...")
        generate_test_video(video)

    print("Loading real CLIP image encoder (openai/clip-vit-base-patch32)...")
    clip_model = CLIPModel.from_pretrained("openai/clip-vit-base-patch32").eval()
    print("Loading YOLOv8 nano...")
    yolo_model = YOLO("yolov8n.pt")
    print("Loading Whisper base...")
    whisper_model = whisper.load_model("base")

    db = setup_db()
    qdrant = QdrantClient(location=":memory:")
    video_id = str(uuid.uuid4())

    print("Ingesting via the real GpuPreprocessor + CLIP + YOLO + Whisper...")
    n = ingest(video, video_id, "cam-1", qdrant, clip_model, yolo_model, whisper_model, db)
    print(f"  indexed {n} frames into Qdrant\n")
    
    print("--- Aux Modalities Check ---")
    detections = db.query(DetectedObject).all()
    print(f"YOLO Detections: {len(detections)}")
    for d in detections:
        print(f"  - t={d.timestamp}s: {d.label} (conf={d.confidence:.2f})")
    transcripts = db.query(AudioTranscript).all()
    print(f"Whisper Transcripts: {len(transcripts)}")
    for t in transcripts:
        print(f"  - t={t.start_time:.1f}-{t.end_time:.1f}s: {t.text!r}")
    print("----------------------------\n")

    # Query each colour; the top hit should fall in that colour's window.
    queries = {"red": "red", "green": "green", "blue": "blue"}
    ok = True
    for colour, q in queries.items():
        resp = search_segments(q, qdrant=qdrant, db=db, limit=3)
        results = resp["results"]
        top_ts = results[0]["timestamp"] if results else None
        top_scene = scene_for(top_ts) if top_ts is not None else "none"
        verdict = "PASS" if top_scene == colour else "FAIL"
        if top_scene != colour:
            ok = False
        ranked = ", ".join(f"t={r['timestamp']:.0f}s({scene_for(r['timestamp'])})" for r in results)
        print(f"QUERY {q!r:8} -> top t={top_ts}s scene={top_scene}  [{verdict}]")
        print(f"           ranked: {ranked}")

    print()
    if ok:
        print("E2E RESULT: PASS — real video ingested and NL queries retrieved the right frames.")
        return 0
    print("E2E RESULT: FAIL — retrieval did not match expected scenes.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
