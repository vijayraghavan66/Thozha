# Local Web attachment extraction

Thozha Web reads text from PNG, JPEG and PDF attachments before passing that text
to the conversation model. This provides OCR and document text extraction; it
does not give the model general visual understanding of a photograph or diagram.
Conversation ownership, upload quotas, idempotency, and the tools-disabled chat
boundary apply to every platform.

## macOS

The existing Swift Vision/PDFKit extractor remains the default. Its system
frameworks and `/usr/bin/swift` must be available. No Tesseract dependency is
introduced on this path.

## Linux and Windows

Install the optional Python document dependencies into the same environment that
runs the backend, from the `openjarvis` directory:

```sh
python -m pip install -e ".[server,documents]"
```

The `documents` extra installs Pillow for image decoding and pypdfium2 for PDF
text extraction and rendering. Embedded PDF text works without an OCR binary.
PNG/JPEG and scanned PDF pages additionally require the free Tesseract executable
and its English (`eng`) language data on the backend host's `PATH`.

On Debian/Ubuntu, the system packages are `tesseract-ocr` and
`tesseract-ocr-eng`. For Windows installation options, use the
[Tesseract installation documentation](https://tesseract-ocr.github.io/tessdoc/Installation.html).
Restart a backend started before its system `PATH` was updated. Verify the
executable and English language data in that same environment:

```sh
tesseract --version
tesseract --list-langs
python -c "from openjarvis.server.document_extraction import document_extraction_status; print(document_extraction_status())"
```

The status function reports dependency discovery only. It does not assert that
language data, model quality, or a particular document has been verified. The
portable adapter uses Tesseract's default language-data location; custom
`TESSDATA_PREFIX` and other inherited provider/process environment values are not
forwarded to parsing processes.

## Limits and failure behavior

- At most 8 MiB per input, 10 PDF pages, and 100,000 UTF-8 bytes of extracted text.
- Image inputs may be at most 10,000 pixels on either edge and 25 million pixels
  overall. PDF rendering uses at most 2 pixels per point and a 5,000-pixel edge.
- A prepared PNG is limited to 32 MiB, and all prepared pages to 64 MiB.
- The portable pipeline has one 45-second document deadline. Parser and OCR
  output are bounded; timed-out children are killed and reaped.
- Input and intermediate files live in a private temporary directory and are
  removed after success or failure. Parsing processes receive an allowlisted
  environment without provider credentials. PDF forms and JavaScript are not
  activated, and file names never become shell commands.
- Missing dependencies or language data return host-unavailable errors (HTTP
  503), malformed or text-free inputs return HTTP 422, and document limit
  violations return HTTP 413. Error responses do not include extracted content
  or local paths.

The API exposes only extracted text to the model and identifies it as untrusted
document content. Existing attachment retention and owner-scoped downloads are
unchanged. These controls limit the local parser's work; they do not claim an OS
sandbox or certify arbitrary third-party decoders as vulnerability-free.

## Verification

The portable test lane uses actual generated PNG/JPEG images, embedded text PDFs,
and a scanned PDF, including real Tesseract inference. It also checks page/image
limits, malformed and blank input, missing OCR, process deadlines, output limits,
environment isolation, private-path validation, and owner-scoped upload-to-chat
context:

```sh
python -m pytest tests/server/test_document_extraction.py -q
```

Image/PDF tests report a skip when their optional dependencies are absent; such a
run is not OCR acceptance. Linux verification does not establish Windows-native
installation or macOS Vision/PDFKit acceptance. The existing Web attachment E2E
test can use this real portable path without injecting an OCR result.
