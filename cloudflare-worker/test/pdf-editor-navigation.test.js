import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const html = readFileSync(new URL("../public/pdf-editor/index.html", import.meta.url), "utf8");

test("Lift PDF text-to-file tile opens the existing live editor in place", () => {
  assert.match(html, /data-operation="text_to_file"/);
  assert.match(html, /document\.addEventListener\("click",event=>[\s\S]*?\.closest\?\.\("\.platform-tool\[data-operation\]"\)[\s\S]*?openEditor\(button\.dataset\.operation\)/);
  assert.match(html, /const textFileTool=operation==="text_to_file"/);
  assert.match(html, /if\(textFileTool\)operation="text_to_pdf"/);
  assert.match(html, /el\("output-type-wrap"\)\.hidden=!textFileTool/);
  assert.match(html, /el\("output_file_type"\)\.value=operation/);
  assert.match(html, /<option value="text_to_pdf">PDF<\/option><option value="text_to_word">Word<\/option>/);
});

test("editor navigation keeps Morph fallback and a guarded Telegram WebView transition", () => {
  assert.match(html, /function morphSwitch\(callback\)/);
  assert.match(html, /document\.startViewTransition\(apply\)/);
  assert.match(html, /if\(!applied\)\{apply\(\);animateFallback\(\);\}/);
  assert.match(html, /setTimeout\(\(\)=>\{\s*if\(!applied\)\{apply\(\);animateFallback\(\);\}\s*\},220\)/);
  assert.match(html, /body\.morph-fallback \.platform-screen,body\.morph-fallback \.workspace,body\.morph-fallback \.compact-header/);
});

test("direct text-to-file entry point still opens the same editor", () => {
  assert.match(html, /new URLSearchParams\(location\.search\)\.get\("tool"\)/);
  assert.match(html, /if\(requestedTool==="text_to_file"\)\{\s*openEditor\("text_to_file"\)/);
});

test("Lift PDF catalogue redesign preserves all 14 tool operations and adds accessible scroll navigation", () => {
  const operations = [...html.matchAll(/class="platform-tool" type="button" data-operation="([^"]+)"/g)].map((match) => match[1]);
  assert.deepEqual(operations, [
    "pdf_to_word", "word_to_pdf", "pdf_to_images", "images_to_pdf",
    "text_to_file", "file_to_text", "excel_to_pdf", "pdf_to_excel",
    "split_pdf", "merge_files", "compress_files", "scanner",
    "edit_pdf", "translate_pdf"
  ]);
  assert.match(html, /id="liftpdf-back-to-top"[^>]*aria-label="العودة إلى أعلى الصفحة"/);
  assert.match(html, /window\.addEventListener\("scroll",updateScrollControl,\{passive:true\}\)/);
  assert.match(html, /window\.scrollTo\(\{top:0,behavior:reduceMotion\?"auto":"smooth"\}\)/);
  assert.match(html, /@keyframes liftpdf-ambient/);
  assert.match(html, /prefers-reduced-motion:reduce/);
  assert.match(html, /body\.choosing-tool \.platform-tool:active/);
  assert.match(html, /@media\(max-width:360px\)/);
});
