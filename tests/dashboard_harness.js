"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const scenario = process.argv[2];
const htmlPath = process.argv[3] || path.join(__dirname, "..", "web", "index.html");
const html = fs.readFileSync(htmlPath, "utf8");

function extractDashboardScript(source) {
  const match = source.match(
    /<script\b[^>]*\bid=["']dashboard-script["'][^>]*>([\s\S]*?)<\/script>/i
  );
  if (!match) {
    throw new Error("dashboard-script not found in web/index.html");
  }
  return match[1];
}

class FakeElement {
  constructor(tagName, options) {
    const settings = options || {};
    this.tagName = String(tagName).toUpperCase();
    this.children = [];
    this._textContent = "";
    this.id = settings.id || "";
    this.className = settings.className || "";
    this.hidden = Boolean(settings.hidden);
    this.disabled = Boolean(settings.disabled);
    this.value = "";
    this.href = "";
    this.target = "";
    this.rel = "";
    this.focused = false;
    this.parentNode = null;
    this.listeners = new Map();
    this.attributes = {};
  }

  get textContent() {
    return this._textContent;
  }

  set textContent(value) {
    this._textContent = value === null || value === undefined ? "" : String(value);
    this.children = [];
  }

  set innerHTML(_value) {
    throw new Error("innerHTML must not be used by the dashboard");
  }

  get innerHTML() {
    throw new Error("innerHTML must not be used by the dashboard");
  }

  appendChild(child) {
    if (!(child instanceof FakeElement)) {
      throw new Error("appendChild expects a FakeElement");
    }
    child.parentNode = this;
    this.children.push(child);
    return child;
  }

  replaceChildren(...nodes) {
    this.children = [];
    this._textContent = "";
    nodes.forEach((node) => this.appendChild(node));
  }

  addEventListener(type, handler) {
    if (!this.listeners.has(type)) {
      this.listeners.set(type, []);
    }
    this.listeners.get(type).push(handler);
  }

  setAttribute(name, value) {
    const key = String(name);
    const text = String(value);
    this.attributes[key] = text;
    if (key === "id") {
      this.id = text;
    } else if (key === "class") {
      this.className = text;
    }
  }

  getAttribute(name) {
    const key = String(name);
    return Object.prototype.hasOwnProperty.call(this.attributes, key)
      ? this.attributes[key]
      : null;
  }

  focus() {
    this.focused = true;
  }
}

function parseStaticElements(source, allElements) {
  const markup = source.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, "");
  const tagPattern = /<([a-zA-Z][\w-]*)([^>]*)>/g;
  const elementsById = new Map();
  let match;
  while ((match = tagPattern.exec(markup)) !== null) {
    const tagName = match[1];
    const attributes = match[2];
    const idMatch = attributes.match(/\bid\s*=\s*["']([^"']+)["']/i);
    if (!idMatch) {
      continue;
    }
    const classMatch = attributes.match(/\bclass\s*=\s*["']([^"']*)["']/i);
    const hidden = /(?:^|\s)hidden(?:\s|=|$)/i.test(attributes);
    const disabled = /(?:^|\s)disabled(?:\s|=|$)/i.test(attributes);
    const element = new FakeElement(tagName, {
      id: idMatch[1],
      className: classMatch ? classMatch[1] : "",
      hidden: hidden,
      disabled: disabled
    });
    elementsById.set(element.id, element);
    allElements.push(element);
  }
  return elementsById;
}

function serializeNode(element) {
  return {
    tag: element.tagName.toLowerCase(),
    id: element.id || null,
    className: element.className || "",
    text: element.textContent,
    hidden: Boolean(element.hidden),
    disabled: Boolean(element.disabled),
    href: element.href || null,
    target: element.target || null,
    rel: element.rel || null,
    focused: Boolean(element.focused),
    children: element.children.map(serializeNode)
  };
}

function deepClone(value) {
  return JSON.parse(JSON.stringify(value));
}

function jsonResponse(status, payload) {
  return {
    ok: status >= 200 && status < 300,
    status: status,
    json: async function () {
      return deepClone(payload);
    }
  };
}

function invalidJsonResponse(status) {
  return {
    ok: status >= 200 && status < 300,
    status: status,
    json: async function () {
      throw new SyntaxError("Unexpected token in JSON");
    }
  };
}

function baseApprovedPayload() {
  return {
    status: "approved",
    topic: "rodent traps",
    report: {
      title: "Rodent trap results",
      key_points: [
        {
          text: "Rats avoided the trap in 8 of 10 trials.",
          evidence_ids: ["e1"]
        }
      ],
      takeaway: "The trap was avoided in most recorded trials.",
      limitations: ["Small sample size."]
    },
    evidence: [
      {
        id: "e1",
        url: "https://example.test/study",
        title: "Trap study",
        date: "2024-01-02",
        trust: 0.9,
        warnings: [
          {
            code: "outdated",
            detail: "The page says: Updated in 2023"
          }
        ],
        text: "Rats avoided the trap in 8 of 10 trials."
      }
    ],
    evaluation: {
      status: "approved",
      feedback: "Every key point is supported.",
      revisions: 0
    }
  };
}

function baseFailedPayload(withReport) {
  return {
    status: "failed",
    topic: "rodent traps",
    report: withReport
      ? {
          title: "Unapproved draft",
          key_points: [
            {
              text: "This draft point could not be approved.",
              evidence_ids: ["e1"]
            }
          ],
          takeaway: "Draft takeaway.",
          limitations: ["The evaluator rejected this draft."]
        }
      : null,
    evidence: [
      {
        id: "e1",
        url: "https://example.test/study",
        title: "Trap study",
        date: null,
        trust: 0.5,
        warnings: [],
        text: "Some retrieved evidence text."
      }
    ],
    evaluation: {
      status: "failed",
      feedback: "Key point 0 was not supported by the cited evidence.",
      revisions: 2
    }
  };
}

function baseNoEvidencePayload() {
  return {
    status: "no_evidence",
    topic: "nothing found",
    report: null,
    evidence: [],
    evaluation: null
  };
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise: promise, resolve: resolve, reject: reject };
}

async function main() {
  const script = extractDashboardScript(html);
  const allElements = [];
  const elementsById = parseStaticElements(html, allElements);
  const calls = [];
  let scenarioFetch = null;

  const document = {
    getElementById: function (id) {
      return elementsById.get(id) || null;
    },
    createElement: function (tagName) {
      const element = new FakeElement(tagName);
      allElements.push(element);
      return element;
    }
  };

  function fetchMock(url, options) {
    const request = {
      url: String(url),
      method: options && options.method ? String(options.method) : null,
      headers: options && options.headers ? deepClone(options.headers) : null,
      body: options && typeof options.body === "string" ? options.body : null,
      credentials: options && options.credentials ? String(options.credentials) : null,
      jsonBody: null
    };
    if (request.body !== null) {
      try {
        request.jsonBody = JSON.parse(request.body);
      } catch (error) {
        request.jsonBody = null;
      }
    }
    calls.push(request);
    if (!scenarioFetch) {
      return Promise.reject(new Error("No fetch configured for this scenario"));
    }
    return scenarioFetch(request, calls.length);
  }

  function snapshot() {
    const ids = {};
    elementsById.forEach((element, id) => {
      ids[id] = serializeNode(element);
    });
    return {
      calls: deepClone(calls),
      ids: ids,
      links: allElements
        .filter((element) => element.tagName === "A")
        .map((element) => ({
          id: element.id || null,
          className: element.className || "",
          text: element.textContent,
          href: element.href || null,
          target: element.target || null,
          rel: element.rel || null
        })),
      createdTags: allElements.map((element) => element.tagName.toLowerCase()),
      focused: allElements
        .filter((element) => element.focused)
        .map((element) => element.id || element.className || element.tagName)
    };
  }

  const context = vm.createContext({
    document: document,
    fetch: fetchMock,
    URL: URL,
    console: console
  });
  vm.runInContext(script, context, { filename: "web/index.html#dashboard-script" });

  const form = elementsById.get("research-form");
  const topicInput = elementsById.get("topic");
  if (!form || !topicInput) {
    throw new Error("Dashboard form elements were not found");
  }
  const submitHandler = (form.listeners.get("submit") || [])[0];
  if (typeof submitHandler !== "function") {
    throw new Error("Dashboard did not register a submit handler");
  }

  function submit(value) {
    if (value !== undefined) {
      topicInput.value = value;
    }
    const event = {
      defaultPrevented: false,
      preventDefault: function () {
        this.defaultPrevented = true;
      }
    };
    const result = submitHandler.call(form, event);
    return { event: event, result: result };
  }

  async function submitAndWait(value) {
    const submitted = submit(value);
    if (submitted.result && typeof submitted.result.then === "function") {
      await submitted.result;
    }
    return submitted.event;
  }

  if (scenario === "approved") {
    scenarioFetch = function () {
      return Promise.resolve(jsonResponse(200, baseApprovedPayload()));
    };
    await submitAndWait("  rodent traps  ");
    return snapshot();
  }

  if (scenario === "failed") {
    scenarioFetch = function () {
      return Promise.resolve(jsonResponse(200, baseFailedPayload(true)));
    };
    await submitAndWait("rodent traps");
    return snapshot();
  }

  if (scenario === "failed_null") {
    scenarioFetch = function () {
      return Promise.resolve(jsonResponse(200, baseFailedPayload(false)));
    };
    await submitAndWait("rodent traps");
    return snapshot();
  }

  if (scenario === "no_evidence") {
    scenarioFetch = function () {
      return Promise.resolve(jsonResponse(200, baseNoEvidencePayload()));
    };
    await submitAndWait("nothing found");
    return snapshot();
  }

  if (scenario === "loading_and_duplicate") {
    const pending = deferred();
    scenarioFetch = function () {
      return pending.promise;
    };
    const first = submit("rodent traps");
    const loadingSnapshot = snapshot();
    const second = submit("rodent traps");
    if (second.result && typeof second.result.then === "function") {
      await second.result;
    }
    const duplicateSnapshot = snapshot();
    pending.resolve(jsonResponse(200, baseApprovedPayload()));
    if (first.result && typeof first.result.then === "function") {
      await first.result;
    }
    return {
      loading: loadingSnapshot,
      duplicate: duplicateSnapshot,
      final: snapshot()
    };
  }

  if (scenario === "network_then_recovery") {
    let attempts = 0;
    scenarioFetch = function () {
      attempts += 1;
      if (attempts === 1) {
        return Promise.reject(new TypeError("Failed to fetch"));
      }
      return Promise.resolve(jsonResponse(200, baseApprovedPayload()));
    };
    await submitAndWait("rodent traps");
    const errorSnapshot = snapshot();
    await submitAndWait("rodent traps");
    return { error: errorSnapshot, recovery: snapshot() };
  }

  if (scenario === "http_error") {
    scenarioFetch = function () {
      return Promise.resolve(
        jsonResponse(400, {
          error: {
            code: "invalid_request",
            message: "<img src=x onerror=alert(1)> Invalid topic."
          }
        })
      );
    };
    await submitAndWait("rodent traps");
    return snapshot();
  }

  if (scenario === "http_error_non_json") {
    scenarioFetch = function () {
      return Promise.resolve(invalidJsonResponse(500));
    };
    await submitAndWait("rodent traps");
    return snapshot();
  }

  if (scenario === "malformed_json") {
    scenarioFetch = function () {
      return Promise.resolve(invalidJsonResponse(200));
    };
    await submitAndWait("rodent traps");
    return snapshot();
  }

  if (scenario === "malformed_shape") {
    scenarioFetch = function () {
      return Promise.resolve(
        jsonResponse(200, {
          status: "approved",
          topic: "rodent traps",
          report: null,
          evidence: [
            {
              id: "e1",
              url: "https://example.test/study",
              title: "Trap study",
              date: null,
              trust: 0.5,
              warnings: [],
              text: "Evidence text."
            }
          ],
          evaluation: {
            status: "failed",
            feedback: "Not approved.",
            revisions: 2
          }
        })
      );
    };
    await submitAndWait("rodent traps");
    return snapshot();
  }

  if (scenario === "unsafe_urls") {
    const payload = baseApprovedPayload();
    const urls = [
      ["e1", "https://safe.example/paper?x=1"],
      ["e2", "http://plain.example/doc"],
      ["e3", "javascript:alert(1)"],
      ["e4", "data:text/html,<script>alert(1)</script>"],
      ["e5", "file:///C:/secret.txt"],
      ["e6", "//protocol-relative.example/x"],
      ["e7", "relative/path"],
      ["e8", " https://spaced.example/ok "],
      ["e9", "https://user:pass@example.com/secret"]
    ];
    payload.report.key_points = [
      { text: "Supported by the first item.", evidence_ids: ["e1"] }
    ];
    payload.evidence = urls.map(([id, url]) => ({
      id: id,
      url: url,
      title: "Source " + id,
      date: "2024-01-02",
      trust: 0.7,
      warnings: [],
      text: "Evidence text for " + id + "."
    }));
    scenarioFetch = function () {
      return Promise.resolve(jsonResponse(200, payload));
    };
    await submitAndWait("rodent traps");
    return snapshot();
  }

  if (scenario === "unsafe_content") {
    const payload = baseApprovedPayload();
    payload.topic = "<img src=x onerror=alert(3)> Untrusted topic";
    payload.report.title = "<img src=x onerror=alert(1)> Report title";
    payload.report.key_points = [
      {
        text: "<script>alert('point')</script> Model point text",
        evidence_ids: ["e1"]
      }
    ];
    payload.report.takeaway = "<a href=\"javascript:alert(1)\">Takeaway link</a>";
    payload.report.limitations = ["<b>Bold limitation</b>"];
    payload.evidence = [
      {
        id: "e1",
        url: "https://example.test/study",
        title: "<svg onload=alert(1)> Source title",
        date: "2024-01-02",
        trust: 0.9,
        warnings: [
          {
            code: "<b>warn</b>",
            detail: "<script>alert('warning')</script> Warning detail"
          }
        ],
        text: "<iframe src=x></iframe> Untrusted page text"
      }
    ];
    payload.evaluation = {
      status: "approved",
      feedback: "<img src=x onerror=alert(2)> Evaluation feedback",
      revisions: 0
    };
    scenarioFetch = function () {
      return Promise.resolve(jsonResponse(200, payload));
    };
    await submitAndWait("rodent traps");
    return snapshot();
  }

  if (scenario === "empty_topic") {
    scenarioFetch = function () {
      return Promise.resolve(jsonResponse(200, baseApprovedPayload()));
    };
    await submitAndWait("   ");
    return snapshot();
  }

  throw new Error("Unknown scenario: " + scenario);
}

main()
  .then((result) => {
    process.stdout.write(JSON.stringify(result));
  })
  .catch((error) => {
    console.error(error && error.stack ? error.stack : String(error));
    process.exit(1);
  });
