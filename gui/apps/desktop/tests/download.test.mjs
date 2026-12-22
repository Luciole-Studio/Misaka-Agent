import assert from "node:assert/strict";
import { test } from "node:test";
import { allowedDownloadName } from "../dist/download.js";

test("Word documents use the same filename checks as other research exports", () => {
  for (const extension of ["docx", "DOCX", "md", "txt", "ris", "json", "zip", "pdf"]) {
    assert.equal(allowedDownloadName("研究报告 第 2 版." + extension), true);
  }
  for (const name of ["报告.docm", "报告.docx.exe", "报告.doc", "a/b.docx", "a\\b.docx", "a:b.docx", ".docx"]) {
    assert.equal(allowedDownloadName(name), false);
  }
});
