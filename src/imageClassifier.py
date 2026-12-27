import numpy as np
from ai_edge_litert.interpreter import Interpreter
from PIL import Image


class ImageClassifier:
    """Runs a TFLite image classification model on the CPU."""

    # Two of the Pi 3B's four cores, leaving the others for ffmpeg's encoding.
    def __init__(self, model_path: str, num_threads: int = 2):
        self._interpreter = Interpreter(model_path=model_path, num_threads=num_threads)
        self._interpreter.allocate_tensors()
        self._input = self._interpreter.get_input_details()[0]
        self._output = self._interpreter.get_output_details()[0]
        _, self._height, self._width, _ = self._input["shape"]

    def predict(self, image_path: str) -> np.ndarray:
        """Return the probability of each class for the given image."""
        with Image.open(image_path) as img:
            img = img.convert("RGB").resize(
                (int(self._width), int(self._height)), Image.Resampling.BILINEAR
            )
        # Raw 0-255 values: the model does its own preprocessing.
        x = np.asarray(img, dtype=np.float32)[np.newaxis]
        self._interpreter.set_tensor(self._input["index"], x)
        self._interpreter.invoke()
        return self._interpreter.get_tensor(self._output["index"])[0]
