import sys
from enum import Enum

import numpy as np

sys.path.insert(0, "src")
from imageClassifier import ImageClassifier


class DetectedType(Enum):
    # visual
    NONE = "none"
    SMOKE = "smoke"
    OIL_LEAK = "oil_leak"

    # sensors
    TEMPERATURE = "temperature"
    NOISE = "noise"

# Ordem das classes usada no treinamento do modelo.
MODEL_CLASSES = [DetectedType.NONE, DetectedType.OIL_LEAK, DetectedType.SMOKE]

model = ImageClassifier("model/model.tflite")
probs = model.predict(sys.argv[1] if len(sys.argv) > 1 else "model/none.jpeg")
predicted = MODEL_CLASSES[int(np.argmax(probs))]
print(predicted)

results = [
    {
        "label": predicted.value,
        "confidence": float(probs[int(np.argmax(probs))]),
    }
]

print(results)