mediamtx
ffmpeg -f v4l2 -input_format mjpeg -video_size 1280x720 -framerate 30 -i /dev/video0 \
  -filter_complex "[0:v]split=2[v_webrtc][v_ai]; \
    [v_webrtc]v360=flat:equirect:ih_fov=120:iv_fov=85:w=1920:h=960:interp=linear,format=yuv420p[out_webrtc]; \
    [v_ai]fps=1,format=yuv420p[out_ai]" \
  -map "[out_webrtc]" -c:v libx264 -preset ultrafast -tune zerolatency -b:v 2500k -f rtsp rtsp://localhost:8554/cam360 \
  -map "[out_ai]" -q:v 3 -update 1 -y /dev/shm/latest_frame.jpg