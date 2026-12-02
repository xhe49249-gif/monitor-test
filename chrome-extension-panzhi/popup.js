const readButton = document.querySelector("#read-button");
const statusElement = document.querySelector("#status");
const results = document.querySelector("#results");
const itemRows = document.querySelector("#item-rows");
const jsonPreview = document.querySelector("#json-preview");
const exportButton = document.querySelector("#export-button");

const unsupportedMessage = "请打开本地盼之王者荣耀列表模拟页。";
const columns = ["商品编号", "商品标题", "挂牌价格"];

function setStatus(message, state = "") {
  statusElement.textContent = message;
  statusElement.dataset.state = state;
}

function clearResults() {
  results.hidden = true;
  if (exportButton.hasAttribute("href")) {
    URL.revokeObjectURL(exportButton.href);
    exportButton.removeAttribute("href");
  }
  itemRows.replaceChildren();
  jsonPreview.value = "";
}

function showResults({ items, duplicates, missingIds }) {
  for (const item of items) {
    const row = itemRows.insertRow();
    for (const field of columns) {
      row.insertCell().textContent = item[field] ?? "—";
    }
  }
  itemRows.closest(".table-scroll").hidden = items.length === 0;

  const json = JSON.stringify(items, null, 2);
  jsonPreview.value = json;
  exportButton.href = URL.createObjectURL(new Blob([json], { type: "application/json;charset=utf-8" }));
  results.hidden = false;

  const messages = [items.length ? `已读取 ${items.length} 条商品。` : "当前列表为空。"];
  if (duplicates) messages.push(`已去除 ${duplicates} 条重复商品。`);
  if (missingIds) messages.push(`有 ${missingIds} 条未展示商品编号。`);
  setStatus(messages.join(" "));
}

async function readCurrentPage() {
  clearResults();
  readButton.disabled = true;
  setStatus("正在检查当前页面…");
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    const tabUrl = tab?.url ? URL.parse(tab.url) : null;
    if (tab?.id === undefined || tabUrl?.protocol !== "http:" || tabUrl.hostname !== "127.0.0.1") {
      setStatus(unsupportedMessage, "error");
      return;
    }

    const [injection] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      world: "ISOLATED",
      func: readPanzhiListings,
    });
    const output = injection?.result;
    if (output?.status === "ok") {
      showResults(output);
    } else if (output?.status === "unsupported_page") {
      setStatus(unsupportedMessage, "error");
    } else {
      setStatus("页面结构异常，无法确认商品列表。", "error");
    }
  } catch {
    setStatus("当前页读取失败，请刷新本地模拟页后重试。", "error");
  } finally {
    readButton.disabled = false;
  }
}

readButton.addEventListener("click", readCurrentPage);
readCurrentPage();
