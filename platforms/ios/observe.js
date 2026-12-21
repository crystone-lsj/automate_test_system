// Fixed read-only projection. No URLs, customer details, field values or chat text.
(() => {
  const one = (css, root = document) => root.querySelector(css);
  const text = e => e?.textContent.trim() || "";
  const viewport = window.visualViewport;
  const facts = ["viewport:" + [viewport.width, viewport.height, viewport.scale].join(",")];
  const visible = e => {
    const r = e.getBoundingClientRect();
    const x = r.x + r.width/2, y = r.y + r.height/2;
    return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility === "visible"
      && getComputedStyle(e).opacity !== "0" && e.contains(document.elementFromPoint(x,y));
  };
  const shown = css => [...document.querySelectorAll(css)].filter(visible);
  const frames = shown("iframe");
  // Never export a route, address ID or query. Match the destination, not
  // the address button or sticky shipping card on the order summary.
  if (/^\/multi-h5\/parent\/address(?:\/|$)/.test(location.pathname) ||
      shown("main.address-page,main.address-form-page").length)
    facts.push("address_view");
  // Script anchors are independent of the live controls offered during recovery.
  const anchor = (name, e) => {
    if (!e || !visible(e) || e.matches(':disabled,[aria-disabled="true"]')) return;
    const r = e.getBoundingClientRect();
    const rect = [r.x-viewport.offsetLeft, r.y-viewport.offsetTop, r.width, r.height];
    facts.push("anchor:" + JSON.stringify([name, rect]));
    facts.push("caption:" + JSON.stringify([name, (e.getAttribute("aria-label") ||
      e.innerText || "").trim().slice(0,160)]));
  };
  const back = shown(".app-nav-bar .left-area .back-btn");
  if (back.length === 1) anchor("back", back[0]);
  let page = "unknown";
  if (one("main.class-list-home")) {
    page = "list";
    if (one(".class-list-home__skeleton-list,.class-list-home__mode-error")) facts.push("list_unready");
    if (one(".course-list-feedback--empty")) facts.push("list_empty");
    const mode = text(one("main.class-list-home .class-mode-tabs__item.is-active"));
    if (mode) facts.push("mode:" + mode);
    const cards = shown("article.bx-course-card.is-clickable, article.course-card");
    const allCards = [...document.querySelectorAll("main.class-list-home .class-list-home__course article")];
    if (allCards.length) facts.push("first_y:" + Math.round(allCards[0].getBoundingClientRect().top));
    const centers = cards.map(c => c.getBoundingClientRect()).map(r => r.top+r.height/2);
    if (centers.length >= 2) {
      const x = viewport.width/2;
      const start = Math.min(...centers), end = Math.max(...centers);
      if (end-start > viewport.height*.15 && [start,end].every(y =>
          document.elementFromPoint(x,y)?.closest("main.class-list-home .class-list-home__course"))) {
        facts.push('anchor:' + JSON.stringify(["scroll", [x-1, start, 2, end-start]]));
      }
    }
    const names = cards.map(c => text(one(".bx-course-card__title,.course-card__title", c)));
    const present = names.filter(Boolean);
    facts.push("cards:" + cards.length, "named:" + present.length,
      "duplicate_titles:" + (present.length !== new Set(present).size));
    const marked = cards.filter(card => card.textContent.includes("诊断"));
    const ranked = [...marked, ...cards.filter(c => !marked.includes(c))];
    facts.push("marked:" + marked.length);
    cards.forEach((card, i) => {
      const code = text(one(".summary-code,.class-code,[data-class-code]", card));
      const rank = ranked.indexOf(card);
      facts.push("card:" + JSON.stringify([rank, names[i], code || null, allCards.indexOf(card)]));
      if (names[i]) {
        anchor("candidate_" + rank, one(".bx-course-card__title,.course-card__title", card));
      }
    });
  } else if (one(".h5-class-detail-page")) {
    page = "detail";
    const root = one(".h5-class-detail-page");
    const title = text(one(".summary-title", root)), code = text(one(".summary-code", root));
    if (title && code) facts.push("class:" + JSON.stringify([title, code]));
    const dialogs = shown('.bx-confirm-dialog,[role="dialog"],.van-dialog');
    const requests = shown(".class-detail-footer button").filter(e =>
      /^诊断后(?:添加(?:选课单)?|报名)$/.test(text(e)));
    if (dialogs.length === 1 && /活动公告|活动推荐|新功能引导/.test(dialogs[0].innerText)) {
      const close = [...dialogs[0].querySelectorAll("button,[role=button]")].filter(e =>
        visible(e) && /^(关闭|暂不查看|稍后再说)$/.test(text(e)));
      if (close.length === 1) anchor("notice_close", close[0]);
    } else if (dialogs.length === 0) {
      facts.push("dialog_absent");
      if (requests.length === 1) anchor("diagnose", requests[0]);
    } else if (dialogs.length === 1 && dialogs[0].innerText.includes("诊断")) {
      const buttons = [...dialogs[0].querySelectorAll("button,[role=button]")].filter(e =>
        visible(e) && /^(进入客服|在线客服)$/.test(text(e)));
      if (buttons.length === 1) anchor("dialog_service", buttons[0]);
      if (!buttons.length) {
        const alternatives = [...dialogs[0].querySelectorAll("button,[role=button]")].filter(e =>
          visible(e) && /^(联系|咨询|联系在线|咨询在线|进入在线)客服$/.test(text(e)));
        if (alternatives.length === 1) anchor("dialog_consult", alternatives[0]);
      }
    }
  } else if (one("main.order-confirm-page")) {
    page = "order";
    const root = one("main.order-confirm-page");
    const total = text(one(".order-summary__total-money,.order-summary__benefit-payable .order-money", root));
    if (total) facts.push("total:" + total);
    root.querySelectorAll(".order-course-card__title-row strong").forEach((e,i) =>
      facts.push("course:" + i + ":" + text(e)));
    const methods = one(".order-pay-methods", root);
    if (methods && methods.getAttribute("aria-busy") !== "true" && !one(".order-pay-methods__error", root))
      facts.push("methods_ready");
    const buttons = [...root.querySelectorAll("button.order-pay-method")];
    facts.push("method_count:" + buttons.length);
    buttons.forEach(e =>
      facts.push("method:" + text(one("strong",e)) + ":" + !e.matches(':disabled,[aria-disabled="true"]')));
  } else if (one(".qiyu-service") || /在线客服|客服中心|七鱼/.test(document.title) ||
             frames.some(e => /qiyukf|qiyu/.test(e.src))) {
    page = "service";
    if (one(".qiyu-service")) facts.push("service_root");
    const title = text(one(".qiyu-service .app-nav-bar .title"));
    if (/^(在线客服|客服中心)$/.test(title)) facts.push("service_title", "dom_service_title");
    if (shown(".qiyu-service .app-nav-bar .left-area .back-btn").length === 1)
      facts.push("dom_service_back");
    if (frames.length === 1 && frames[0].getAttribute("src") &&
        !shown(".qiyu-service .loading-wrap").length) facts.push("frame_present");
    facts.push("visible_frames:" + frames.length);
    frames.forEach((e,i) => {
      const doc = e.contentDocument;
      facts.push("frame:" + i + ":" + (!doc ? "inner_unavailable" : doc.readyState));
      if (doc?.querySelector("textarea,[contenteditable=true]")) facts.push("frame_input:" + i);
    });
    if (shown("textarea,[contenteditable=true]").length) facts.push("input_visible");
  }
  const interactive = 'a,button,summary,label,[role=button],[role=link],[role=tab],[role=menuitem],' +
    '[role=checkbox],[role=radio],[onclick],[tabindex],input[type=button],input[type=submit]';
  const dialog = 'dialog,[role=dialog],[aria-modal=true],.bx-confirm-dialog,.van-dialog,.van-popup';
  for (const e of document.querySelectorAll("body *")) {
    if (e.closest('textarea,[contenteditable=true],[inert],[aria-disabled=true],:disabled,[aria-hidden=true]'))
      continue;
    if (!e.matches(interactive) && !e.onclick && !e.__vnode?.props?.onClick &&
        !(getComputedStyle(e).cursor === "pointer" && getComputedStyle(e.parentElement).cursor !== "pointer"))
      continue;
    if (!visible(e)) continue;
    const r = e.getBoundingClientRect();
    const region = e.closest(dialog) ? "dialog" : e.closest("footer,[class*=footer]") ? "footer" :
      e.closest("header,nav,[class*=nav-bar]") ? "header" : "body";
    const label = e.getAttribute("aria-label") || e.getAttribute("title") ||
      e.getAttribute("alt") || e.innerText || "";
    facts.push("control:" + JSON.stringify([label.trim().replace(/\s+/g," ").slice(0,160),
      e.localName, region, [r.x-viewport.offsetLeft, r.y-viewport.offsetTop, r.width, r.height]]));
  }
  return {visible: document.visibilityState === "visible", ready: document.readyState === "complete",
          page, facts};
})()
