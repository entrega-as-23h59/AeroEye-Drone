import tensorflow as tf

# Load your trained model (.keras or .h5)
model = tf.keras.models.load_model("model/07_ModelT_FE_Aug_Dropout_FineTuning.keras")

# Convert to LiteRT / TFLite format
converter = tf.lite.TFLiteConverter.from_keras_model(model)

# Optional: shrinks model size and speeds up CPU inference on the Pi 3B
converter.optimizations = [tf.lite.Optimize.DEFAULT]

tflite_model = converter.convert()

with open("model/model.tflite", "wb") as f:
    f.write(tflite_model)
