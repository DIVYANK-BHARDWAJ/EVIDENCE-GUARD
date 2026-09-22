import cv2
import os
import subprocess

def split_video(video_path: str, output_dir: str, fps: int = 1) -> dict:
    """
    Extracts frames from a video at the specified fps and extracts the audio track.
    Returns a dict with 'frames' (list of dicts) and 'audio_path' (str or None).
    """
    print(f"Splitting video {video_path}")
    if not os.path.exists(output_dir):
        os.makedirs(output_dir, exist_ok=True)
        
    audio_path = os.path.join(output_dir, "audio.wav")
    try:
        print("Extracting audio via ffmpeg...")
        subprocess.run(
            ["ffmpeg", "-i", video_path, "-q:a", "0", "-map", "a", audio_path, "-y"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True
        )
    except Exception as e:
        print(f"Warning: No audio track found or ffmpeg failed for {video_path}")
        audio_path = None
        
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise ValueError(f"Could not open video: {video_path}")
        
    video_fps = cap.get(cv2.CAP_PROP_FPS)
    if video_fps == 0 or video_fps != video_fps:
        video_fps = 30.0
        
    frame_interval = max(1, int(video_fps / fps))
    
    extracted_frames = []
    frame_count = 0
    saved_count = 0
    
    while True:
        ret, frame = cap.read()
        if not ret:
            break
            
        if frame_count % frame_interval == 0:
            timestamp_sec = frame_count / video_fps
            frame_filename = os.path.join(output_dir, f"frame_{saved_count:05d}.jpg")
            cv2.imwrite(frame_filename, frame)
            
            extracted_frames.append({
                "path": frame_filename,
                "timestamp": timestamp_sec,
                "frame_index": frame_count
            })
            saved_count += 1
            
        frame_count += 1
        
    cap.release()
    print(f"Extracted {saved_count} frames to {output_dir}")
    
    return {
        "frames": extracted_frames,
        "audio_path": audio_path
    }
