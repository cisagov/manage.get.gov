// From src, install requirements and npm dependencies, then run gulp copyAssets and gulp compile.
// Set ALPINE_CSP_JS to a local copy of the Alpine CSP script referenced by base.html.
// Run node --test registrar/tests/browser/dns-record-type.test.mjs with Python on PATH.
// Puppeteer uses its installed Chrome or PUPPETEER_EXECUTABLE_PATH.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { after, before, test } from "node:test";
import puppeteer from "puppeteer";

const origin = "http://localhost";
const recordsPath = "/domain/1/dns/records";
const modal = "#domain-dns-record-type-switcher";
const preview = "#form-container .dns-record-preview-text";
let browser;
let fixture;
let alpine;

before(async () => {
    assert.ok(process.env.ALPINE_CSP_JS, "Set ALPINE_CSP_JS to the local Alpine CSP script");
    alpine = readFileSync(process.env.ALPINE_CSP_JS);
    fixture = JSON.parse(
        execFileSync("python", ["-m", "registrar.tests.browser.dns_record_form_fixture"], {
            env: { PATH: process.env.PATH },
            encoding: "utf8",
        }),
    );
    browser = await puppeteer.launch();
});

after(async () => browser?.close());

async function openAddForm(t) {
    const page = await browser.newPage();
    t.after(() => page.close());
    page.setDefaultTimeout(4000);

    const errors = [];
    page.on("pageerror", (error) => errors.push(error));
    t.after(() => assert.deepEqual(errors, []));

    // Serve only the rendered fixture and local assets. Capture Save without an external DNS call.
    const submissions = [];
    await page.setRequestInterception(true);
    page.on("request", (request) => {
        const url = new URL(request.url());
        if (url.hostname === "cdn.jsdelivr.net" && url.pathname.startsWith("/npm/@alpinejs/csp@")) {
            return request.respond({
                body: alpine,
                contentType: "application/javascript",
                headers: { "Access-Control-Allow-Origin": "*" },
            });
        }
        if (url.origin !== origin) return request.abort();
        if (request.method() === "POST") {
            submissions.push(Object.fromEntries(new URLSearchParams(request.postData())));
            return request.respond({ status: 204 });
        }
        if (url.pathname === "/" || url.pathname === recordsPath) {
            return request.respond({ body: fixture.html, contentType: "text/html" });
        }
        if (url.pathname === "/public/django_htmx/htmx-2.js") {
            return request.respond({ body: fixture.htmx, contentType: "application/javascript" });
        }
        const asset = url.pathname.match(/^\/public\/(js\/[\w.-]+\.js|css\/styles\.css)$/);
        if (!asset) return request.respond({ status: 404 });
        return request.respond({
            body: readFileSync(`registrar/assets/${asset[1]}`),
            contentType: asset[1].endsWith(".js") ? "application/javascript" : "text/css",
        });
    });
    await page.goto(origin);
    await page.click("#add-dnsrecord-button");
    await page.waitForSelector("#id_type", { visible: true });
    return { page, submissions };
}

async function chooseType(page, key) {
    // Typeahead on a native select produces the trusted change event used by the registrar.
    await page.focus("#id_type");
    await page.keyboard.press(key);
}

async function fillRecord(page, content, priority) {
    await page.waitForSelector("#id_content", { visible: true });
    await page.type("#id_name", "www");
    await page.type("#id_content", content);
    await page.type("#id_comment", "Keep this comment");
    await page.select("#id_ttl", "3600");
    if (priority) await page.type("#id_priority", priority);
}

function formState(page) {
    return page.$eval("#form-container", (form) => {
        const data = new FormData(form);
        data.delete("csrfmiddlewaretoken");
        return {
            fields: Object.fromEntries(data),
            label: form.querySelector("label[for=id_content]").textContent.trim(),
            preview: form.querySelector(".dns-record-preview-text").textContent,
            required: form.querySelector("#id_content").required,
        };
    });
}

const transitions = [
    {
        from: "A",
        start: ["a"],
        to: "AAAA",
        key: "a",
        dismissals: ["back", "close", "Escape"],
        content: "192.0.2.10",
        label: "IPv4 address",
        previewText: "www.example.test points to 192.0.2.10.",
    },
    {
        from: "AAAA",
        start: ["a", "a"],
        to: "A",
        key: "a",
        dismissals: ["close"],
        content: "2001:db8::1",
        label: "IPv6 address",
        previewText: "www.example.test points to 2001:db8::1.",
    },
    {
        from: "CNAME",
        start: ["c"],
        to: "PTR",
        key: "p",
        dismissals: ["Escape"],
        content: "target.example.test",
        label: "Target",
        previewText: "www.example.test is an alias of target.example.test.",
    },
    {
        from: "MX",
        start: ["m"],
        to: "TXT",
        key: "t",
        dismissals: ["back"],
        priority: "10",
        content: "mail.example.test",
        label: "Mail server",
        previewText: "mail.example.test handles mail for www.example.test.",
    },
    {
        from: "TXT",
        start: ["t"],
        to: "MX",
        key: "m",
        dismissals: ["close"],
        content: "example text",
        label: "Content",
        previewText: "www.example.test has a record with content example text.",
    },
    {
        from: "PTR",
        start: ["p"],
        to: "CNAME",
        key: "c",
        dismissals: ["back"],
        content: "target.example.test",
        label: "Domain name",
        previewText: "target.example.test points to www.example.test in a reverse lookup.",
    },
];

for (const { from, start, to, key, dismissals, priority, content, label, previewText } of transitions) {
    test(`${from} to ${to} preserves the draft on ${dismissals.join(", ")}`, async (t) => {
        const { page, submissions } = await openAddForm(t);
        for (const startKey of start) await chooseType(page, startKey);
        await fillRecord(page, content, priority);
        await page.focus("#id_type");
        const original = await formState(page);
        assert.equal(original.fields.type, from);
        assert.equal(original.label.replace(/\s*\*$/, ""), label);
        assert.equal(original.preview, previewText);
        assert.equal(original.required, true);
        assert.equal(original.fields.priority, priority);

        // A rejected selection must leave the existing controls and live preview in place.
        await page.$eval(preview, (element) => {
            window.originalPreviewNodes = [...element.childNodes];
        });
        for (const dismissal of dismissals) {
            await chooseType(page, key);
            await page.waitForSelector(`${modal}.is-visible`);
            assert.deepEqual(await formState(page), original);
            if (dismissal === "Escape") {
                await page.keyboard.press("Escape");
            } else {
                const selector =
                    dismissal === "close"
                        ? '[aria-label="Close this window"]'
                        : "button[data-close-modal]:not(.usa-modal__close)";
                await page.click(`${modal} ${selector}`);
            }
            await page.waitForSelector(`${modal}.is-hidden`);
            assert.equal(await page.$eval("#id_type", (select) => select === document.activeElement), true);
            assert.deepEqual(await formState(page), original);
            const announcement = await page.$eval(
                '.dns-record-preview-announce[aria-live="polite"]',
                (element) => element.textContent,
            );
            assert.equal(announcement, `DNS record preview text: ${previewText}`);
        }
        assert.equal(
            await page.$eval(preview, (element) =>
                window.originalPreviewNodes.every((node, index) => element.childNodes[index] === node),
            ),
            true,
        );

        const post = page.waitForResponse((response) => response.request().method() === "POST");
        await page.click('#form-container button[type="submit"]');
        await post;
        assert.equal(submissions.length, 1);
        delete submissions[0].csrfmiddlewaretoken;
        assert.deepEqual(submissions[0], original.fields);
    });
}

test("confirming after dismissal applies the latest attempted type and discards the draft", async (t) => {
    const { page } = await openAddForm(t);
    await chooseType(page, "a");
    await fillRecord(page, "192.0.2.10");
    await chooseType(page, "a");
    await page.waitForSelector(`${modal}.is-visible`);
    await page.keyboard.press("Escape");
    await page.waitForSelector(`${modal}.is-hidden`);
    await chooseType(page, "m");
    await page.waitForSelector(`${modal}.is-visible`);
    await page.click("#record-type-switch-confirm-button");
    await page.waitForSelector(`${modal}.is-hidden`);
    await page.waitForFunction(
        (selector) => document.querySelector(selector).textContent === "[mail server] handles mail for [name].",
        {},
        preview,
    );

    const updated = await formState(page);
    assert.equal(updated.fields.type, "MX");
    for (const field of ["name", "content", "priority", "comment"]) {
        assert.equal(updated.fields[field], "");
    }
    assert.match(updated.label, /^Mail server/);
    assert.equal(updated.required, true);
    assert.equal(await page.$eval("#id_type", (select) => select === document.activeElement), true);
});

test("dismissing preserves validation and confirmation waits for the Add form refresh", async (t) => {
    const { page } = await openAddForm(t);
    await chooseType(page, "a");
    await fillRecord(page, "192.0.2.10");
    await page.$eval("#id_content", (field) => {
        field.insertAdjacentHTML("afterend", '<span class="usa-error-message">Synthetic field error</span>');
    });

    await chooseType(page, "a");
    await page.waitForSelector(`${modal}.is-visible`);
    await page.click(`${modal} button[data-close-modal]`);
    await page.waitForSelector(`${modal}.is-hidden`);
    assert.equal(
        await page.$eval("#form-container .usa-error-message", (error) => error.textContent),
        "Synthetic field error",
    );

    await chooseType(page, "m");
    await page.waitForSelector(`${modal}.is-visible`);
    // Deliver an unrelated swap during the confirmation click, before the real GET can return.
    await page.evaluate(() => {
        document.addEventListener(
            "click",
            () => {
                const button = document.getElementById("add-dnsrecord-button");
                button.dispatchEvent(new CustomEvent("htmx:afterSwap", { bubbles: true }));
                window.typeWhileRefreshing = document.getElementById("id_type").value;
            },
            { once: true },
        );
    });
    await page.click("#record-type-switch-confirm-button");
    assert.equal(await page.evaluate(() => window.typeWhileRefreshing), "A");

    await page.waitForFunction(
        (selector) => document.querySelector(selector).textContent === "[mail server] handles mail for [name].",
        {},
        preview,
    );
    assert.equal(await page.$("#form-container .usa-error-message"), null);
    assert.equal((await formState(page)).fields.type, "MX");
});
