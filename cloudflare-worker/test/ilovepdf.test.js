import test from "node:test";
import assert from "node:assert/strict";
import { runILovePdf } from "../src/ilovepdf.js";

test("iLovePDF task lifecycle uploads, processes and downloads a PDF", async () => {
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({url:String(url),method:init.method||"GET",headers:init.headers,body:init.body});
    if (String(url).endsWith("/v1/start/compress")) return Response.json({server:"api.example.ilovepdf.com",task:"task-123"});
    if (String(url).endsWith("/v1/upload")) return Response.json({server_filename:"server-file-1"});
    if (String(url).endsWith("/v1/process")) return Response.json({status:"TaskSuccess"});
    if (String(url).endsWith("/v1/download/task-123")) return new Response(new Uint8Array([0x25,0x50,0x44,0x46,0x2d,0x31]),{status:200});
    throw new Error("Unexpected URL: "+url);
  };
  try {
    const result=await runILovePdf({ILOVEAPI_SECRET_KEY:"test-secret"},"compress",[
      {name:"sample.pdf",type:"application/pdf",bytes:new Uint8Array([1,2,3])}
    ],{compression_level:"recommended"});
    assert.equal(result.ext,"pdf");
    assert.deepEqual(Array.from(result.bytes.slice(0,5)),[0x25,0x50,0x44,0x46,0x2d]);
    assert.equal(calls.length,4);
    assert.equal(calls[0].headers["X-Api-Key"],"test-secret");
    const body=JSON.parse(calls[2].body);
    assert.equal(body.tool,"compress");
    assert.equal(body.files[0].server_filename,"server-file-1");
    assert.equal(body.compression_level,"recommended");
  } finally { globalThis.fetch=originalFetch; }
});

test("iLovePDF helper refuses to run without a server-side secret", async () => {
  await assert.rejects(
    () => runILovePdf({},"compress",[{name:"a.pdf",bytes:new Uint8Array([1])}]),
    /ILOVEAPI_SECRET_KEY/
  );
});
