mediamtx

ffmpeg -f v4l2 -input_format mjpeg -video_size 1280x720 -framerate 30 -i /dev/video0 \
-filter_complex "[0:v]split=2[v_webrtc][v_ai]; \
[v_webrtc]v360=flat:equirect:ih_fov=120:iv_fov=85:h_fov=120:v_fov=85:w=426:h=302:interp=linear,pad=1280:640:(ow-iw)/2:(oh-ih)/2:color=black,format=yuv420p[out_webrtc]; \
[v_ai]fps=1,format=yuv420p[out_ai]" \
-map "[out_webrtc]" -c:v libvpx -deadline realtime -cpu-used 8 -threads 4 -slices 4 \
-lag-in-frames 0 -auto-alt-ref 0 -error-resilient 1 -g 30 -b:v 1500k -maxrate 1500k -bufsize 1M \
-an -fflags nobuffer -flags low_delay -rtsp_transport tcp -f rtsp rtsp://127.0.0.1:8554/cam360 \
-map "[out_ai]" -q:v 3 -update 1 -y /dev/shm/latest_frame.jpg
