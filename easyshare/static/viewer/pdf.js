// PDF viewer that runs inside the content sandbox. The PDF is untrusted input, so it is
// parsed here, in an opaque origin with no access to the application, and never on the
// trusted origin. Script execution inside PDFs and eval are off.
import * as pdfjs from "/_pdfjs/pdf.min.mjs";

pdfjs.GlobalWorkerOptions.workerSrc = "/_pdfjs/pdf.worker.min.mjs";

const host = document.getElementById("pages");
const status = document.getElementById("status");
const MAX_PAGES = 500;

function fail() {
  status.textContent = host.dataset.error;
  status.hidden = false;
}

async function main() {
  const doc = await pdfjs.getDocument({
    url: host.dataset.file,
    isEvalSupported: false,
    enableXfa: false,
    disableRange: true,
    disableStream: true,
    disableAutoFetch: true,
  }).promise;
  status.hidden = true;
  const count = Math.min(doc.numPages, MAX_PAGES);
  const pending = new Map();
  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting || !pending.has(entry.target)) continue;
      const render = pending.get(entry.target);
      pending.delete(entry.target);
      observer.unobserve(entry.target);
      render().catch(fail);
    }
  }, { rootMargin: "800px 0px" });

  for (let number = 1; number <= count; number++) {
    const page = await doc.getPage(number);
    const base = page.getViewport({ scale: 1 });
    const width = Math.min(host.clientWidth - 16, 1100);
    const scale = width / base.width;
    const viewport = page.getViewport({ scale });
    const canvas = document.createElement("canvas");
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", host.dataset.pageLabel.replace("{n}", number).replace("{total}", doc.numPages));
    canvas.style.width = Math.floor(viewport.width) + "px";
    canvas.style.height = Math.floor(viewport.height) + "px";
    host.appendChild(canvas);
    pending.set(canvas, async () => {
      const ratio = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.floor(viewport.width * ratio);
      canvas.height = Math.floor(viewport.height * ratio);
      await page.render({
        canvasContext: canvas.getContext("2d"),
        viewport,
        transform: ratio !== 1 ? [ratio, 0, 0, ratio, 0, 0] : null,
      }).promise;
    });
    observer.observe(canvas);
  }
}

main().catch(fail);
