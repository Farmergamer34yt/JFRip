FROM python:3.13-slim-trixie AS ffmpeg
RUN apt-get update && apt-get install -y --no-install-recommends gcc make nasm pkg-config curl ca-certificates libc6-dev libdvdnav-dev libdvdread-dev libx264-dev && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN curl -fsSL https://github.com/FFmpeg/FFmpeg/archive/refs/tags/n7.1.1.tar.gz -o ffmpeg.tar.gz \
    && echo "f117507dc501f2a6c11f9241d8d0c3213846cfad91764361af37befd6b6c523d  ffmpeg.tar.gz" | sha256sum -c - \
    && tar xzf ffmpeg.tar.gz --strip-components 1
RUN ./configure --prefix=/opt/ffmpeg --disable-autodetect --disable-everything --disable-doc --disable-debug --disable-network --disable-ffplay \
  --enable-gpl --enable-libdvdnav --enable-libdvdread --enable-libx264 \
  --enable-demuxer=dvdvideo,mpegps,mpegvideo,ac3,dts,mp3,matroska --enable-muxer=matroska,null \
  --enable-decoder=mpeg1video,mpeg2video,h264,hevc,ac3,dca,mp2,mp3,pcm_dvd,flac,dvdsub \
  --enable-encoder=libx264,flac,dvdsub,wrapped_avframe,pcm_s16le \
  --enable-parser=mpegvideo,h264,ac3,dca,mpegaudio,flac,dvdsub \
  --enable-filter=bwdif,scale,format,setsar,aresample,aformat,null,anull --enable-bsf=null,extract_extradata,mpeg2_metadata \
  --enable-protocol=file,pipe \
    && make -j"$(nproc)" && make install \
    && mkdir -p /opt/ffmpeg/lib && ldd /opt/ffmpeg/bin/ffmpeg | awk '/dvd|x264/ {print $3}' | xargs -r cp -Lt /opt/ffmpeg/lib

FROM python:3.13-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/ffmpeg/bin:$PATH \
    LD_LIBRARY_PATH=/opt/ffmpeg/lib:/config/lib \
    CONFIG_DIR=/config \
    MEDIA_DIR=/media \
    PORT=8490
RUN apt-get update && apt-get install -y --no-install-recommends lsdvd tzdata libdvdcss4 && rm -rf /var/lib/apt/lists/*
COPY --from=ffmpeg /opt/ffmpeg/bin /opt/ffmpeg/bin
COPY --from=ffmpeg /opt/ffmpeg/lib /opt/ffmpeg/lib
RUN ffmpeg -hide_banner -demuxers | grep -q dvdvideo && command -v lsdvd

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py drive.py identify.py library.py ./
COPY static ./static

EXPOSE 8490
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s CMD ["python", "-c", "import os,urllib.request as u; u.urlopen('http://127.0.0.1:%s/api/health' % os.environ['PORT'], timeout=4)"]
CMD ["python", "app.py"]
