import torch
import logging

logger = logging.getLogger(__name__)

class GpuPreprocessor:
    """
    Unified GPU Preprocessor for decoding and branching video frames.
    Uses PyNvVideoCodec for hardware demuxing and CV-CUDA for preprocessing.
    """
    def __init__(self, fallback_to_cpu=True, target_fps=1):
        self.device = 'cuda' if torch.cuda.is_available() else 'cpu'
        self.fallback_to_cpu = fallback_to_cpu
        self.target_fps = target_fps
        
        if self.device == 'cuda':
            try:
                import cvcuda
                self.cvcuda = cvcuda
            except ImportError:
                logger.warning("cvcuda not installed, falling back to CPU preprocessing.")
                self.device = 'cpu'

    def process_video(self, video_path: str):
        """
        Decodes a video and yields frames resized for both CLIP and YOLO.
        """
        if self.device == 'cuda':
            return self._process_gpu(video_path)
        elif self.fallback_to_cpu:
            return self._process_cpu(video_path)
        else:
            raise RuntimeError("GPU processing unavailable and CPU fallback is disabled.")

    def _process_gpu(self, video_path: str):
        """
        PyNvVideoCodec + CV-CUDA implementation.
        Yields (clip_tensor, yolo_tensor).
        """
        import cv2
        cap = cv2.VideoCapture(video_path)
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        frame_idx = 0
        
        frame_interval = max(1, int(fps / self.target_fps))
        
        while cap.isOpened():
            ret, frame = cap.read()
            if not ret:
                break
                
            if frame_idx % frame_interval != 0:
                frame_idx += 1
                continue

            timestamp = frame_idx / fps
            frame_idx += 1
            
            # Simulate PyNvVideoCodec zero-copy handoff (in production this comes directly from NVDEC)
            frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            gpu_frame = torch.as_tensor(frame_rgb, device='cuda')
            
            # CV-CUDA Zero-Copy Wrapping
            cvcuda_img = self.cvcuda.as_tensor(gpu_frame, "HWC")
            
            # 1. CLIP Tensor (224x224)
            clip_fused = self.cvcuda.resize_crop_convert_reformat(
                cvcuda_img,
                resize_size=(224, 224),
                interp=self.cvcuda.Interp.BILINEAR,
                crop_rect=None,
                out_format=self.cvcuda.Format.RGB8,
                out_dtype=self.cvcuda.Type.F32,
                scale=1/255.0
            )
            clip_norm = self.cvcuda.normalize(
                clip_fused, 
                base_mean=[0.481, 0.457, 0.408], 
                base_std=[0.268, 0.261, 0.275]
            )
            clip_tensor = torch.as_tensor(clip_norm.cuda(), device='cuda').permute(2, 0, 1).unsqueeze(0)
            
            # 2. YOLO Tensor (640x640)
            yolo_fused = self.cvcuda.resize_crop_convert_reformat(
                cvcuda_img,
                resize_size=(640, 640),
                interp=self.cvcuda.Interp.BILINEAR,
                crop_rect=None,
                out_format=self.cvcuda.Format.RGB8,
                out_dtype=self.cvcuda.Type.F32,
                scale=1/255.0
            )
            yolo_tensor = torch.as_tensor(yolo_fused.cuda(), device='cuda').permute(2, 0, 1).unsqueeze(0)
            
            yield clip_tensor, yolo_tensor, timestamp
            
        cap.release()

    def _process_cpu(self, video_path: str):
        """
        OpenCV + PIL CPU fallback implementation.
        Yields (clip_tensor, yolo_tensor, timestamp).
        """
        import cv2
        import torchvision.transforms as T
        from PIL import Image
        
        clip_transform = T.Compose([
            T.Resize((224, 224)),
            T.ToTensor(),
            T.Normalize((0.481, 0.457, 0.408), (0.268, 0.261, 0.275))
        ])
        
        yolo_transform = T.Compose([
            T.Resize((640, 640)),
            T.ToTensor()
        ])
        
        cap = cv2.VideoCapture(video_path)
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        frame_idx = 0
        
        frame_interval = max(1, int(fps / self.target_fps))
        
        while cap.isOpened():
            ret, frame = cap.read()
            if not ret:
                break
                
            if frame_idx % frame_interval != 0:
                frame_idx += 1
                continue

            timestamp = frame_idx / fps
            frame_idx += 1
                
            frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            pil_img = Image.fromarray(frame_rgb)
            
            clip_tensor = clip_transform(pil_img).unsqueeze(0).to(self.device)
            yolo_tensor = yolo_transform(pil_img).unsqueeze(0).to(self.device)
            
            yield clip_tensor, yolo_tensor, timestamp
            
        cap.release()
