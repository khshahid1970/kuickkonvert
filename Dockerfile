# KuickKonvert -- production image
# Office<->PDF needs LibreOffice; PDF<->image needs poppler-utils;
# PDF compression prefers Ghostscript. All three are system packages that
# most "just run pip install" hosting platforms (Render's native Python env,
# Railway's default Nixpacks Python build, etc.) do NOT include -- so deploy
# this app from this Dockerfile, not from a bare requirements.txt build.
#
# Font packages (added 2026-08-27): fonts-dejavu alone is NOT enough for
# accurate Word/Excel/PowerPoint -> PDF conversion. Verified in testing that
# a .docx set to Calibri (Word's own default body font) silently rendered
# in DejaVu Sans instead when only fonts-dejavu was installed -- DejaVu has
# different character widths than Calibri, which changes line wrapping and
# page breaks, not just appearance. fonts-crosextra-carlito/-caladea and
# fonts-liberation are free, metric-compatible substitutes for Microsoft's
# Calibri/Cambria and Arial/Times New Roman/Courier New respectively (same
# character widths, so line breaks and page counts match; the letterforms
# are similar but not pixel-identical to the proprietary originals, which
# can't legally be redistributed). Installing them measurably fixed the
# substitution in testing.
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice \
    poppler-utils \
    ghostscript \
    fonts-dejavu \
    fonts-crosextra-carlito \
    fonts-crosextra-caladea \
    fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# Package 2 (24 Oct 2026): install the COMPLETE pinned list (every dependency
# at an exact version, see requirements-lock.txt), so the image matches the
# public repository exactly; "pip check" stops the build on any conflict.
COPY requirements.txt requirements-lock.txt ./
RUN pip install --no-cache-dir -r requirements-lock.txt && pip check

COPY . .
RUN mkdir -p tmp

# Run as a non-root user (review hardening, 10 Oct 2026). LibreOffice,
# Ghostscript and the app write only inside /app/tmp -- each conversion runs in
# its own job folder there, with the LibreOffice profile (-env:UserInstallation)
# and TMPDIR pointed into that folder -- so the app needs no write access to
# $HOME or anywhere else in the image. Verified: LibreOffice converts a .docx to
# PDF cleanly as a non-root user with exactly this layout. Port is 8080 (>1024),
# so no privileged bind is needed.
RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

ENV PORT=8080
EXPOSE 8080

# --max-requests: each worker is replaced with a fresh process after about
# 200 requests, so memory that Python keeps after a large conversion is
# handed back to the system (added 2026-10-05 after out-of-memory restarts).
# Release 11 (B9-fix, approved 14 Dec 2026): --max-requests raised from 200 to
# 2000 and --max-requests-jitter from 50 to 500. Render Metrics (8-14 Dec) showed
# 14 x 502 in 31,650 requests, and the 502s seen on 26 Nov and 14 Dec matched
# both workers restarting together (about 50 restarts in 11 hours). Ten times
# fewer restarts makes that less likely; memory use was 0.2-0.4 GB of 2 GB.
# Keep-alive, workers, threads and timeout are unchanged (one change at a time).
# Measure 502s for 7 days after deploy against 14/31,650; rollback = 200/50.
# --keep-alive 120 (Release 10.3, 26 Nov 2026): Gunicorn's default is 2 s. Behind
# Render's proxy, an idle connection that Gunicorn closes while the proxy still
# reuses it can surface as an occasional 502 (16 of 32,841 requests, 20-26 Nov).
# Gunicorn's docs: "When Gunicorn is deployed behind a load balancer, it often
# makes sense to set this to a higher value." Render does not publish its proxy
# idle timeout, so 120 s is a tested setting, compared against that baseline.
CMD ["gunicorn", "app:app", "--bind", "0.0.0.0:8080", "--workers", "2", "--threads", "4", "--timeout", "180", "--keep-alive", "120", "--max-requests", "2000", "--max-requests-jitter", "500"]
