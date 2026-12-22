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
    const heading = text(one(".app-nav-bar .title"));
    if (heading) facts.push("heading:" + heading);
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
    const footer = one(".class-detail-footer",root);
    if (footer) {
      facts.push("badge:" + (text(one(".footer-tool__cart-count",footer)) || "0"));
      anchor("cart",one("button:has(.footer-tool__cart-icon)",footer));
      for (const e of footer.querySelectorAll("button")) {
        if (text(e)==="已添加选课单") facts.push("added");
        if (/^添加(?:至)?选课单$/.test(text(e))) anchor("add",e);
      }
    }
    const sheet = one(".class-replace-sheet");
    if (sheet && /更换已选课程|已添加同类型课程/.test(text(sheet))) {
      facts.push("replacement:"+JSON.stringify([
        [...sheet.querySelectorAll(".class-replace-sheet__reserved .bx-course-card__title")].map(text),
        text(one(".class-replace-sheet__badge--new",sheet)?.parentElement?.querySelector(".bx-course-card__title"))]));
      anchor("replace",one(".class-replace-sheet__confirm",sheet));
    }
    const dialogs = shown('.bx-confirm-dialog,[role="dialog"],.van-dialog');
    const requests = shown(".class-detail-footer button").filter(e =>
      /^诊断后(?:添加(?:选课单)?|报名)$/.test(text(e)));
    if (dialogs.length === 1 && /活动公告|活动推荐|新功能引导/.test(dialogs[0].innerText)) {
      const close = [...dialogs[0].querySelectorAll("button,[role=button]")].filter(e =>
        visible(e) && /^(关闭|暂不查看|稍后再说)$/.test(text(e)));
      if (close.length === 1) anchor("notice_close", close[0]);
    } else if (dialogs.length === 0) {
      facts.push("dialog_absent");
      for (const [key, selector, label] of [["footer_service", ".class-detail-footer .footer-tool", "客服"],
                                            ["map", ".summary-location button.minor-button", "导航"]]) {
        const targets = shown(selector).filter(e => text(e) === label);
        if (targets.length === 1) anchor(key, targets[0]);
      }
      if (requests.length === 1) anchor("diagnose", requests[0]);
    } else if (dialogs.length === 1 && dialogs[0].innerText.includes("诊断")) {
      facts.push("diagnosis_dialog");
      const cancel = [...dialogs[0].querySelectorAll("button,[role=button]")].filter(e =>
        visible(e) && /^(取消|放弃诊断)$/.test(text(e)));
      if (cancel.length === 1) anchor("abandon", cancel[0]);
      const buttons = [...dialogs[0].querySelectorAll("button,[role=button]")].filter(e =>
        visible(e) && /^(进入客服|在线客服)$/.test(text(e)));
      if (buttons.length === 1) anchor("dialog_service", buttons[0]);
      if (!buttons.length) {
        const alternatives = [...dialogs[0].querySelectorAll("button,[role=button]")].filter(e =>
          visible(e) && /^(联系|咨询|联系在线|咨询在线|进入在线)客服$/.test(text(e)));
        if (alternatives.length === 1) anchor("dialog_consult", alternatives[0]);
      }
    }
  } else if (one(".learning-header__entry,.total-session,.lesson-detail,.pad-required,.pad-optional-card,.homework-phone")) {
    const path = location.pathname + location.hash.split("?")[0];
    const params = new URLSearchParams(location.search || location.hash.split("?")[1] || "");
    const record = (key, value) => facts.push(key + ":" + JSON.stringify(value));
    if (/\/afterClass\/(required|optional)(\/|$)/i.test(path)) {
      page = /\/required/i.test(path) ? "practice" : "topic";
      record("assignment", [params.get("classId"),params.get("lessonId")]);
      const lesson = text(one(".lesson-title,.course-title,.pad-required__lesson-title"));
      if (lesson) facts.push("assignment_title:"+lesson);
      const exercise = e => text(e).match(/温故知新|课堂落实|自我巩固/)?.[0];
      const active = exercise(one(".pad-required__tab.is-active,.result-tabs .active"));
      if (active) facts.push("active:" + active);
      for (const card of document.querySelectorAll(".homework-phone .accessory-card,.pad-required .pad-block")) {
        const name = exercise(one(".accessory-title,.pad-block__name",card));
        const status = text(one(".submitted-label,.pad-block__status",card));
        if (name && !/已提交|批改中|判题中|已批改|已完成|待订正/.test(status))
          facts.push("pending:"+name);
      }
      const pending = document.body.innerText.replace(/\s/g,"").match(/(温故知新|课堂落实|自我巩固)(?:还未|尚未|未)提交/);
      if (pending) facts.push("unsubmitted:" + pending[1]);
      shown(".pad-submit-bar__button,.submit-footer .submit-button").forEach(e => anchor("capture",e));
      [...document.querySelectorAll(".pad-optional-card,.optional-card")].forEach((e,i) => {
        const key = e.id || text(one(".pad-optional-card__index,.optional-card-content header > span",e));
        const result = !!one(".pad-optional-card__result,.answer-content",e);
        const wrong = /judge-circle/.test(one(".pad-optional-card__judge",e)?.src || "") ||
          /待订正|作答错误/.test(text(one(".pad-optional-card__status,.answer-status.wrong:not(.correct)",e)));
        record("question",[i,key,result,wrong]);
        anchor("video_"+i,one(".pad-video-card,.optional-video__cover",e));
        anchor("photo_"+i,one(".pad-capture-card,.capture-button",e));
      });
    } else if (one(".lesson-detail")) {
      page = "lessons";
      facts.push("homework_course:"+text(one(".course-info-card .course-title")));
      shown('.lesson-item .course-header-button[aria-expanded="false"]').forEach((e,i)=>anchor("expand_"+i,e));
      shown(".accessory-group__row").forEach((e,i)=>{
        const parent = e.closest(".lesson-item");
        const button = one(".accessory-group__button",e);
        const link = button?.closest("a[href]") || one("a[href]",e);
        const query = link ? new URL(link.href, location.href).searchParams : null;
        // Only project the two business keys, never the URL or component state.
        let classId = query?.get("classId") || parent?.dataset.classId || params.get("classId");
        let lessonId = query?.get("lessonId") || parent?.dataset.lessonId;
        for (let vm = e.__vueParentComponent; vm && !lessonId; vm = vm.parent) {
          const props = vm.props || {};
          lessonId = props.lessonId || props.lesson?.lessonId || props.lessonInfo?.lessonId;
          classId ||= props.classId || props.lesson?.classId;
        }
        record("work_identity",[i,classId ? String(classId) : null,lessonId ? String(lessonId) : null]);
        record("work",[i,text(one(".accessory-group__title",e.closest(".accessory-group"))),
          text(one(".accessory-group__label",e)),text(button),
          parent && text(one(".lesson-title,.course-title",parent))]);
        anchor("exercise_"+i,button || e);
      });
    } else if (one(".total-session .course-list-container,.total-session .course-card")) {
      page = "courses";
      [...document.querySelectorAll(".course-card")].forEach((e,i)=>{
        const title = one(".course-title",e);
        record("learning_card",[i,text(title)]);
        anchor("course_"+i,title);
      });
    } else {
      page = "learning";
      shown(".learning-header__entry").filter(e=>/^(全部课程|所有课程|查看全部课程)$/.test(text(e)))
        .forEach(e=>anchor("courses",e));
    }
    if (!back.length) shown(".pad-nav__back,.lesson-detail .back-btn,.nav-back").forEach(e=>anchor("back",e));
  } else if (one("main.shopping-cart-page")) {
    page = "cart";
    const root = one("main.shopping-cart-page");
    const blocks = [...root.querySelectorAll(".class-block")];
    if (one(".shopping-cart-page__empty",root) && !blocks.length) facts.push("cart_empty");
    if (one(".shopping-cart-page__skeleton-list",root)) facts.push("cart_loading");
    for (const [name,selector] of Object.entries({manage:"manage-entry",choose:"empty-action",
        select_all:"manage-all",delete:"manage-delete",checkout:"checkout"}))
      anchor(name,one(".shopping-cart-page__"+selector,root));
    if (one('.shopping-cart-page__manage-all[aria-checked="true"]',root)) facts.push("all_selected");
    const msg = text(one(".shopping-cart-page__delete-dialog h2")).replace(/\s/g,"");
    if (msg) facts.push("delete_message:"+msg);
    shown(".shopping-cart-page__delete-dialog-actions button").filter(e=>text(e)==="删除").forEach(e=>anchor("clear",e));
    let index=0;
    blocks.forEach((b,i)=>{
      const card=b.closest(".subject-card");
      const fields=[text(one(".subject-card__title-tags__name",card)),text(one(".subject-tag",card)),
        text(one(".class-block__header-main > span:first-child",b))];
      facts.push("block:"+JSON.stringify([i,...fields]));
      anchor("detail_"+i,one("button.class-block__detail",b));
      for (const check of b.querySelectorAll(".lesson-row__check")) {
        facts.push("choice:"+JSON.stringify([index,i,check.getAttribute("aria-checked")==="true",!check.disabled]));
        anchor("check_"+index++,check);
      }
    });
    if (!one('.shopping-cart-page__price-loading,[aria-busy="true"]',root))
      facts.push("quote:"+text(one(".shopping-cart-page__total-price__num",root)));
  } else if (one("main.order-confirm-page")) {
    page = "order";
    const root = one("main.order-confirm-page");
    anchor("pay",one(".order-confirm-page__pay",root));
    anchor("address",one(".order-confirm-page__address-card,.order-confirm-page__add-address",root));
    if (one(".order-confirm-page__address-card strong",root)) facts.push("has_address");
    if (one(".order-confirm-page__agreement-input:checked",root)) facts.push("agreed");
    const coupon = [...root.querySelectorAll("button.order-summary__action,button.order-summary__single-coupon,button.order-benefit-plan__coupon")]
      .filter(e=>text(e.firstElementChild)==="优惠券");
    if (coupon.length) facts.push("coupon_present");
    coupon.forEach(e=>anchor("coupon",e));
    facts.push("active_method:"+text(one(".order-pay-method--active strong",root)));
    const total = text(one(".order-summary__total-money,.order-summary__benefit-payable .order-money", root));
    if (total) facts.push("total:" + total);
    root.querySelectorAll(".order-course-card__title-row strong").forEach((e,i) => {
      facts.push("course:" + i + ":" + text(e));
      const card = e.closest(".order-course-card");
      if (!card || !text(e)) return;
      const subject = text(one(".subject-tag,.order-course-card__subject",card));
      const terms = [...new Set([...card.innerText.matchAll(/秋季|春季|寒假|暑假|暑期/g)].map(m=>m[0]))];
      facts.push("enrollment:" + JSON.stringify([text(e),subject,terms]));
    });
    const methods = one(".order-pay-methods", root);
    if (methods && methods.getAttribute("aria-busy") !== "true" && !one(".order-pay-methods__error", root))
      facts.push("methods_ready");
    const buttons = [...root.querySelectorAll("button.order-pay-method")];
    facts.push("method_count:" + buttons.length);
    buttons.forEach((e,i)=>{
      anchor("method_"+i,e);
      facts.push("channel:"+JSON.stringify([i,text(one("strong",e)),
        !e.matches(':disabled,[aria-disabled="true"]') && visible(e)]));
    });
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
