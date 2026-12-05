# Models and ONNX Runtime

## Immutable snapshot

| Item | Value |
|---|---|
| Upstream | docling.rs `v2.94.2`, commit `cf57df5ad9855ccbdf16fb08dd0c59858282c712` |
| Snapshot | `models-v1-4bf6ab59c6bf` (GitHub release of docling.rs) |
| `SHA256SUMS` digest | `4bf6ab59c6bf29c4ec75e7b2c98069c2befdfec085a26fa2e3c7b5ea5e5003bd` (also the snapshot name's suffix) |
| Downloader | upstream `scripts/install/download_dependencies.sh --with-fonts`, run from the pinned submodule |
| Component manifest | `cli/models-manifest.json`, embedded in the adapter at compile time |

At build time, `scripts/models.py fetch --dest build/models` does the following:

1. It runs the pinned downloader against the snapshot.
2. It checks every file against the snapshot's `SHA256SUMS` and `models.json`.
3. It compares the result with `cli/models-manifest.json`: exact file set,
   sizes and SHA-256.

`ci_config.py assemble` copies the result to `Resources/models/` and
verifies it again. `package_component.py` refuses to package a component
whose models do not verify.

At runtime the checks happen at two levels:

* The adapter checks presence and sizes before every conversion and returns
  `missing_models`. `models_corrupt` is returned when a size or hash fails.
* The engine runs with `DOCLING_RS_MODELS_VERIFY=require`, so the upstream
  hash verification is mandatory, not best-effort.

`capabilities()` reports `resources.models.complete` and lists the missing
files. Nothing is ever downloaded at runtime.

Liberation font provenance: the downloader takes the Liberation fonts from
Debian's `fonts-liberation_2.1.5-3_all.deb` on deb.debian.org. Their digests
were first computed from Ubuntu's package of the same version, because Debian
was unreachable from the authoring sandbox. The real download on the CI
Intel runner (run 47539330083, 2026-12-05) found the same sizes but different
bytes, and the manifest now pins Debian's digests as observed there.

## CPU execution settings

| Setting | Value |
|---|---|
| Execution provider | `DOCLING_RS_EP=cpu` (no CoreML, CUDA, DirectML or XNNPACK) |
| ONNX Runtime telemetry | `ORT_DISABLE_TELEMETRY=1`, always set by the adapter. Official 1.29.0/1.31.0 builds and the vendored Intel build all contain the posix usage-telemetry client (OneCollector uploads; device ID under `~/Library/Application Support/Microsoft/DeveloperTools/.onnxruntime` or `~/.cache/Microsoft/DeveloperTools/.onnxruntime`) |
| Model verification | `DOCLING_RS_MODELS_VERIFY=require` |
| Fonts | `DOCLING_RS_SYSTEM_FONTS=0`, `DOCLING_RS_FONT_DIRS=Resources/models/fonts` |
| Chunk tokenizer | `DOCLING_CHUNK_TOKENIZER=Resources/models/chunk/tokenizer.json` (also passed as `--chunk-tokenizer`) |
| Batch parallelism | `--jobs 1` |

## ONNX Runtime per architecture

| Target | How ORT is provided | Build feature |
|---|---|---|
| macOS arm64 | ORT 1.31.0 statically linked by the `ort` crate. The prebuilt is downloaded at **build time**, pinned by the upstream `Cargo.lock` | default (`ort` download-binaries) |
| Windows x64 | same as arm64, with a static CRT | default |
| macOS x86_64 | no prebuilt exists, and the 1.31.0 source is gone (Microsoft removed `github.com/microsoft/onnxruntime` around 2026-11-17). The component uses the maintainer's vendored, signed and notarized universal source build of **ORT 1.29.0** ([miyako/onnx-genai](https://github.com/miyako/onnx-genai/tree/main/onnxruntime) at `964c4ac6`, source revision `2e2543fb` per its `BUILD_INFO.json`). `scripts/onnxruntime_intel.py` extracts its x86_64 slice, which ships as `Resources/bin/macOS/libonnxruntime.dylib` and is loaded through `ORT_DYLIB_PATH` | `ort-load-dynamic` |

The Intel runtime is a release gate, not an optional extra.
`onnxruntime_intel.py` first checks every downloaded file against its pinned
SHA-256. On macOS it then inspects the slice:

* thin x86_64 only;
* system-only dynamic dependencies (`otool -L` allowlist);
* exports `OrtGetApiBase`;
* no non-CPU execution provider symbols;
* `codesign --verify --strict` passes.

It records the source pins, `BUILD_INFO.json`, the signature, the SHA-256 and
the minimum macOS version in `onnxruntime-manifest.json`. That file ships as
`Resources/licenses/onnxruntime-1.29.0-build.json`.

The Intel engine runs on ORT 1.29 while the other targets use 1.31. This works
because the `ort` crate requires only API 17 or later. The models' numerical
behavior on 1.29 is checked by the native Intel real-engine tests in CI. If
the Intel library is missing or fails to load, conversions return
`missing_onnxruntime`.

## Licenses

| Group | License |
|---|---|
| Layout (`layout_heron*`), OCR (`ocr_*`), ASR (`asr/*`), chunk tokenizer | Apache-2.0 |
| TableFormer | CDLA-Permissive-2.0 AND Apache-2.0 |
| Picture classifier | MIT |
| Liberation fonts 2.1.5 | OFL-1.1 |
| DejaVu fonts | DejaVu Fonts License |

The authoritative per-file license is the manifest's `license` field.
Notices ship next to the assets in `Resources/models/` (`MODELS_NOTICE.md`,
`LICENSE-*`, `models.json`, `SHA256SUMS`).

## Assets

Total: 71 files, 923,177,556 bytes.

| Path | Bytes | SHA-256 | License |
|---|---:|---|---|
| `LICENSE-Apache-2.0.txt` | 10,280 | `074e6e32c86a4c0ef8b3ed25b721ca23aca83df277cd88106ef7177c354615ff` | LicenseRef-Record |
| `LICENSE-BSD-3-Clause.txt` | 1,485 | `ae8fd386099f71444a5defbbe93764e40f6182dc71ac6be31ee839498f6e8b25` | LicenseRef-Record |
| `LICENSE-CDLA-Permissive-2.0.txt` | 2,354 | `4531a67d443284d93ffed0803df5b10634aff21c3d77e381f2d48af01d875868` | LicenseRef-Record |
| `LICENSE-MIT.txt` | 1,078 | `b05785f9f18e6716bab63424b11454513b9943a222595b70411009202fc592b5` | LicenseRef-Record |
| `LICENSE-pdfium-binaries.txt` | 1,177 | `ba26c1263131696b86c10496b5066b918a20b7161822a80c274d0080105f6c93` | BSD-3-Clause |
| `MODELS_NOTICE.md` | 11,459 | `2b334a854da0ebe7eb0a64be71233a61b73ee39e3cd77a71b71f2809913fc526` | LicenseRef-Record |
| `SHA256SUMS` | 3,790 | `4bf6ab59c6bf29c4ec75e7b2c98069c2befdfec085a26fa2e3c7b5ea5e5003bd` | LicenseRef-Record |
| `asr/added_tokens.json` | 34,604 | `9715fd2243b6f06a5858b5e32950d2853f73dd5bc201aafcf76f5082a2d8acd1` | Apache-2.0 |
| `asr/decoder_model.onnx` | 118,397,483 | `ab79e3f2a9a3d98f159f853a3172120a38af7eb5f7863d706aa7d39c228f009e` | Apache-2.0 |
| `asr/encoder_model.onnx` | 32,904,992 | `6642befb640f950d4a8cbbd17834d59e7e75f575b81ccf213e06b050623ab1dd` | Apache-2.0 |
| `asr/vocab.json` | 1,036,584 | `50d6a919f0a0601d56a04eb583c780d18553aa388254ba3158eb6a00f13e2c1a` | Apache-2.0 |
| `chunk/tokenizer.json` | 466,247 | `be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037` | Apache-2.0 |
| `en_dict.txt` | 190 | `5662df9d2d03f0e8ca0d3b0649d6acbab904b6a14b3d3521463c71c37c668ce3` | Apache-2.0 |
| `export_record.json` | 26,883 | `903740ec555190a59b9f11d4d679e2cc72d6625c04860a1065e65fccc036e029` | LicenseRef-Record |
| `fonts/dejavu/DejaVuMathTeXGyre.ttf` | 577,708 | `40da67c0b6b03076504fbda4bf3e7b4f20b35999c98063019a3392fe9b1294fe` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSans-Bold.ttf` | 705,684 | `e6476c1b80502924294eed40894c5b18e06c181444ca953e5334262df9c27724` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSans-BoldOblique.ttf` | 643,292 | `eb436dca0c2594b73d8b603b892e374fdfd8d885d25ffb4f18df4c4c0b49e50f` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSans-ExtraLight.ttf` | 355,380 | `6cb0746a1f68d176bebe83752cee35ebdf726cb1a1e88a01fc038ddf76de9ea8` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSans-Oblique.ttf` | 635,416 | `4af75fa16ee6d3ad43e1ecec41862c24954af26a55c6bb1ebb27bd486a50f5f4` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSans.ttf` | 757,076 | `7da195a74c55bef988d0d48f9508bd5d849425c1770dba5d7bfc6ce9ed848954` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSansCondensed-Bold.ttf` | 665,028 | `38098d0b8edd8430a0f53fb2831b5d36037563a998a620d3c87a4d7591766d20` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSansCondensed-BoldOblique.ttf` | 611,836 | `43f9fd6b77edf174553cf94857c77c63de7ddb0c6751fd1390e73223518e128f` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSansCondensed-Oblique.ttf` | 599,292 | `dc3526fa25fae4278c4e34b47d4c049b6923421c70921032a0db11bfe9c1b0cf` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSansCondensed.ttf` | 680,264 | `8550cd5ca1acb65a8fc7877c46939cd0b4d909f8e7bc1e24716873d918c5e549` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSansMono-Bold.ttf` | 331,992 | `bce60f1b4421acd9ea51ba6623d7024ecbe6817a953e3654df62a5e6bdf8f769` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSansMono-BoldOblique.ttf` | 253,580 | `91713a71d550bba22c2a6b2bb2a9ad8f9a159e12e4e9f0a5b2677998ba21213e` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSansMono-Oblique.ttf` | 251,932 | `742097840c541870e8d6dc5c9b37bb1ceeea6c0dedd1d475faf903ef9df734b0` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSansMono.ttf` | 340,712 | `b4a6c3e4faab8773f4ff761d56451646409f29abedd68f05d38c2df667d3c582` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSerif-Bold.ttf` | 356,088 | `c47b5527bcdc8dcf9ea8c77054454c5a884beaca2f44851a2a823ee639cbf07f` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSerif-BoldItalic.ttf` | 347,460 | `8d3dd3d31350309042ed226af82b34539bd773518e6107cb352712853ba80308` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSerif-Italic.ttf` | 345,996 | `2e39b1d50f90b933b00c7bb54a96afd3f86419b3d717c7cf202e36f2d4973e47` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSerif.ttf` | 380,132 | `42d1edeb7952f31b1f96d767ed7030b08a39e0c372b0071641518864e2bffb51` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSerifCondensed-Bold.ttf` | 331,244 | `e09aa87c60c3e8de7f4e6c7bfeec8fd9489b6cd975e3033259bca3d6009aed18` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSerifCondensed-BoldItalic.ttf` | 346,508 | `4cfc5a3700c72413f51c4bb54f09617401a0a63eccb9ff577713e20afa047fa5` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSerifCondensed-Italic.ttf` | 345,324 | `dfe5bf5336d62ca71de419cccf7fd18ab19a57245dc392891ee76347129807e1` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/DejaVuSerifCondensed.ttf` | 346,664 | `685dcdfb8daf32a453d3426a4eb8d881c72146ddd999229354fb757511357995` | LicenseRef-DejaVu-Fonts |
| `fonts/dejavu/LICENSE` | 8,816 | `7a083b136e64d064794c3419751e5c7dd10d2f64c108fe5ba161eae5e5958a93` | LicenseRef-DejaVu-Fonts |
| `fonts/liberation/LICENSE` | 5,756 | `f32df582a2aab128c07b2f7e36e7b928dc5f6bd82657b905c04f91459f9e5cf9` | OFL-1.1 |
| `fonts/liberation/LiberationMono-Bold.ttf` | 308,068 | `ddce09ee3483b2d5faf61f0baba8592e76e0ac6dd4ab36683e5334c288bf5eef` | OFL-1.1 |
| `fonts/liberation/LiberationMono-BoldItalic.ttf` | 284,184 | `2ec6f3e5bd9b24c7fb04c229a1ee64f600e4072c03a041c96c2d62974c2ede2c` | OFL-1.1 |
| `fonts/liberation/LiberationMono-Italic.ttf` | 281,608 | `016743fc425a1b61eb349c72c02f3da6a1349d1da7a5d9aded27321397eed955` | OFL-1.1 |
| `fonts/liberation/LiberationMono-Regular.ttf` | 319,624 | `5883330d94debd992952cd8f0571b225f478c2d797d3f36c7521b0a5c9bde0f2` | OFL-1.1 |
| `fonts/liberation/LiberationSans-Bold.ttf` | 414,568 | `1b5f2da6f4cadce4c05b9ecebe3a6fcd374eb95ae443605e799f4c3287978939` | OFL-1.1 |
| `fonts/liberation/LiberationSans-BoldItalic.ttf` | 409,108 | `352e9dc2be89f210dbd3c0fd5dfaf97135de70e0beb5f22378601861462493a7` | OFL-1.1 |
| `fonts/liberation/LiberationSans-Italic.ttf` | 415,920 | `93ff5260834141b6f9d8f2b846d427f3a5dc492dbdce8ebdad406e38a38f34bb` | OFL-1.1 |
| `fonts/liberation/LiberationSans-Regular.ttf` | 410,820 | `bade59d822652f76e6941aa87b40a87c13d1cc70db98ededb5011127efafd1d3` | OFL-1.1 |
| `fonts/liberation/LiberationSerif-Bold.ttf` | 370,196 | `443a4dbd694b6e4689925947b456e0532e10b19c90fa32eb39ea6c2cd9db9ebd` | OFL-1.1 |
| `fonts/liberation/LiberationSerif-BoldItalic.ttf` | 376,892 | `4b2635d2ec4d992373dcae577c742a98ecfd841ffc1b8a103b5f10db163dbc7a` | OFL-1.1 |
| `fonts/liberation/LiberationSerif-Italic.ttf` | 375,760 | `de18fe26337e03241952dca46398d5b66f3c5738d080bfd284f66e67b926f597` | OFL-1.1 |
| `fonts/liberation/LiberationSerif-Regular.ttf` | 393,692 | `9caef765d2e891c10dd73658894f01e660fe0c1c83e0bda7d6edf561d8f623d4` | OFL-1.1 |
| `layout_heron.onnx` | 172,208,540 | `4f6125ab049d2844c85f13f3d9db527c6aeee88e5da2cf15e08379d456ad55d2` | Apache-2.0 |
| `layout_heron_int8.onnx` | 68,695,321 | `387be1f67bd58ec7fc575c53966492890d91af0810866bb383af45a18cc66161` | Apache-2.0 |
| `models.json` | 54,178 | `dd0cf4f18ef68c2f178c8a915b5f419bfcd6be99ac1b94058197fbef7463f571` | LicenseRef-Record |
| `ocr_det.onnx` | 9,929,594 | `090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f` | Apache-2.0 |
| `ocr_rec.onnx` | 10,690,752 | `897a3ededb38fee0dae2c1ccee38241f37df202c9509e3abca02e9217c5ee615` | Apache-2.0 |
| `ocr_rec_en.onnx` | 8,967,018 | `ef7abd8bd3629ae57ea2c28b425c1bd258a871b93fd2fe7c433946ade9b5d9ea` | Apache-2.0 |
| `ocr_rec_v6.onnx` | 21,234,383 | `6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884` | Apache-2.0 |
| `ocr_rec_v6_dict.txt` | 74,947 | `b5f2bfe2bdd9448429e3e82b51c789775d9b42f2403d082b00662eb77e401c5d` | Apache-2.0 |
| `ocr_textline_ori.onnx` | 1,018,508 | `54379ae5174d026780215fc748a7f31910dee36818e63d49e17dc598ecc82df7` | Apache-2.0 |
| `picture_classifier.onnx` | 16,940,439 | `27ffc48c27ae4e12c99b6f6de0dd730005245e47b70dd0c1339e62cbac3ec4c0` | MIT |
| `ppocr_keys_v1.txt` | 26,250 | `a1c84d9bdb9ab29043c58896224d32941783eb821629618416dcb08f12886492` | Apache-2.0 |
| `tableformer/bbox.onnx` | 52,234 | `a3cd88ae198bd8ae3338fbb89cf2f054474c964ae5001611727db7240eaf1125` | CDLA-Permissive-2.0 AND Apache-2.0 |
| `tableformer/bbox.onnx.data` | 39,618,560 | `e936773730de30a2d10528f69e064fd9fd222259aa65078c421f3186b5b7e36a` | CDLA-Permissive-2.0 AND Apache-2.0 |
| `tableformer/decoder.onnx` | 427,022 | `6d375047368e0374dff7cb60bfda4df2cc459f05ec091b6223ec082b8155fd53` | CDLA-Permissive-2.0 AND Apache-2.0 |
| `tableformer/decoder.onnx.data` | 77,832,192 | `e72d3dff7a2cf4b6f490facb8518dc134ab715e483e8cdbd7e914fd5f19c20bd` | CDLA-Permissive-2.0 AND Apache-2.0 |
| `tableformer/decoder_int8.onnx` | 49,877,279 | `833a5d156d9ab7ab30230e2d827d5030a51092f59015d0a337b222bb47a6b267` | CDLA-Permissive-2.0 AND Apache-2.0 |
| `tableformer/decoder_kv.onnx` | 350,250 | `c87f0ff1c314179921c0332bbee6bb1207535643a132a4a9dc4905d3a3f573a5` | CDLA-Permissive-2.0 AND Apache-2.0 |
| `tableformer/decoder_kv.onnx.data` | 115,580,928 | `e71523a8b7603f983088b04c9d5cb4203be117e4a0e5950028ae46a9e98103eb` | CDLA-Permissive-2.0 AND Apache-2.0 |
| `tableformer/decoder_kv_layers.onnx` | 248,935 | `59846d2639dff5d18c2d356c77f629465d9dde8c63ab48d39a92d32609e94a99` | CDLA-Permissive-2.0 AND Apache-2.0 |
| `tableformer/encoder.onnx` | 107,827,334 | `6042884931d4a5b0c651676e53d7b40d6658fbc3d0c197ed5bf37386ff8aa96b` | CDLA-Permissive-2.0 AND Apache-2.0 |
| `tableformer/encoder_fp16.onnx` | 54,040,666 | `3fb23e039b635ad34ac8a8984d9521e6bb596bd8bac2be1ce16b02deb4fb52d8` | CDLA-Permissive-2.0 AND Apache-2.0 |
