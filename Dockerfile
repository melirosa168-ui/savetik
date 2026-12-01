FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# repo is flat: put pages in static/ and ad codes in ads/
RUN mkdir -p static ads && mv -f index.html app.js style.css privacy.html terms.html dmca.html contact.html static/ 2>/dev/null; mv -f head.html banner.html ads/ 2>/dev/null; true
# Always use the newest yt-dlp on start (TikTok changes often)
CMD pip install -q -U yt-dlp && uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips="*" --workers 1
