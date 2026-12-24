FROM python:3.12-slim

RUN apt-get update && \
    apt-get install -y --no-install-recommends mkvtoolnix ca-certificates tzdata openssh-client xz-utils && \
    rm -rf /var/lib/apt/lists/*

# rclone: descargas de la unidad de Drive de la web (binario estático)
COPY --from=rclone/rclone:1.76.0 /usr/local/bin/rclone /usr/local/bin/rclone

# 7-Zip oficial (7zz): abre los .rar (RAR5, cifrados) de la fuente alternativa,
# que el 7z de Debian no lee. Versión y suma fijadas.
ADD --checksum=sha256:2b539cf067b2ad48e1baa5093dbaa8818b73542d1222a0ffde9dc5f2922ea62e \
    https://github.com/ip7z/7zip/releases/download/26.06/7z2606-linux-x64.tar.xz /tmp/7z.tar.xz
RUN tar -xJf /tmp/7z.tar.xz -C /usr/local/bin 7zz && rm /tmp/7z.tar.xz && 7zz i > /dev/null

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py ./
COPY automator/ ./automator/

RUN mkdir -p /data/tmp

EXPOSE 5000

CMD ["gunicorn", "-w", "1", "--threads", "4", "-b", "0.0.0.0:5000", "--timeout", "120", "app:app"]
