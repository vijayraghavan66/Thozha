# Web image input and local document extraction

Thozha Web accepts PNG, JPEG and PDF attachments. An image-capable conversation
engine receives normalized PNG/JPEG pixels together with any readable OCR text.
PDFs provide extracted text only. Engines without an explicit image capability
continue to receive OCR text; a newly attached photo without readable text fails
with `image_input_unsupported` instead of pretending that the model saw it.
Conversation ownership, upload quotas, idempotency, and the tools-disabled chat
boundary apply to every platform.

The Codex adapter uses the installed SDK's `ImageInput` and `TextInput` types in
both streamed and buffered turns. This is an input-interface capability check;
successful live model interpretation still requires host authentication and a
live acceptance test. No separate paid image provider or API key is introduced.

## Image preparation on every platform

Install the existing `documents` extra in the backend environment, including on
macOS when sending image pixels:

```sh
python -m pip install -e ".[server,documents]"
```

The isolated Pillow worker verifies the decoded format, dimensions and frame
count, applies EXIF orientation, and re-encodes a fresh opaque RGB canvas. Source
EXIF/GPS, comments, ICC profiles and other metadata are omitted from model input.
Transparency is composited on white. Animated PNGs are rejected. The original
upload remains available only through its existing owner-scoped download route;
its stored hash and idempotency behavior are unchanged.

Each model image is at most 1600 pixels per edge and 2 MiB encoded. A model turn
contains at most five distinct recent images and 10 MiB of encoded pixels,
selected newest first within the last 24 conversation messages. Older omitted
images receive a text notice; a new message that cannot fit fails with
`image_context_limit`. Pixel preparation has a 15-second subprocess deadline.
The model receives inline image bytes, never arbitrary remote URLs or local paths.

Non-text photos upload successfully even when OCR finds no characters or
Tesseract is unavailable. Missing Pillow or an invalid image still fails at
upload. A preparation failure at generation time becomes the durable
`image_preparation_failed` state, including after an SSE `accepted` event.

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
OCR for PNG/JPEG and scanned PDF pages additionally requires the free Tesseract
executable and its English (`eng`) language data on the backend host's `PATH`.
Image-pixel input does not require Tesseract.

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
- Missing required dependencies return host-unavailable errors (HTTP 503),
  malformed inputs, animated images and text-free PDFs return HTTP 422, and
  document limit violations return HTTP 413. Optional image OCR failure does
  not discard validated pixels. Errors never include document content or paths.

The API identifies image pixels and extracted text as untrusted content and
keeps conversation tools disabled. Event details contain only counts and byte
totals; image bytes and document text never enter activity or failure logs.
These controls limit the local parser's work; they do not claim an OS sandbox or
certify arbitrary third-party decoders as vulnerability-free.

## Verification

The portable test lane uses actual generated PNG/JPEG images, embedded text PDFs,
and a scanned PDF, including real Tesseract inference. It also checks page/image
limits, malformed and blank input, missing OCR, process deadlines, output limits,
environment isolation, private-path validation, and owner-scoped upload-to-chat
context:

```sh
python -m pytest tests/server/test_document_extraction.py -q
python -m pytest tests/server/test_web_image_attachments.py tests/engine/test_codex_sdk_images.py -q
```

Image/PDF tests report a skip when their optional dependencies are absent; such a
run is not OCR acceptance. Linux verification does not establish Windows-native
installation or macOS Vision/PDFKit acceptance. The existing Web attachment E2E
test can use this real portable path without injecting an OCR result. Image tests
decode real local images and exercise the actual installed SDK's pure input
serializer with fake transports. They do not make a provider request or establish
photo/diagram/handwriting interpretation accuracy.
