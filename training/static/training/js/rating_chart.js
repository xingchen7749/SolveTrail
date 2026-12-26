(() => {
  const series = JSON.parse(document.getElementById("rating-series").textContent);
  const chart = document.querySelector(".rating-chart");
  const account = chart.querySelector("#rating-account");
  const mode = chart.querySelector("#rating-mode");
  const canvas = chart.querySelector(".rating-canvas");
  const svg = canvas.querySelector("svg");
  const empty = canvas.querySelector(".rating-empty");
  const detail = chart.querySelector(".rating-detail");
  const dates = new Intl.DateTimeFormat("sv-SE", {timeZone: "Asia/Shanghai"});
  const colors = {
    gray: "#e2e4e3", brown: "#eedac7", green: "#c8edbd", cyan: "#ade5d8", blue: "#c9d2fa",
    purple: "#e7c5f2", yellow: "#f9edb2", orange: "#f9d6ac", red: "#f6c3c3",
    darkOrange: "#f7c18d", darkRed: "#edabab", ruby: "#df919d",
  };
  const bands = {
    codeforces: [[0, "gray"], [1200, "green"], [1400, "cyan"], [1600, "blue"], [1900, "purple"],
                 [2100, "orange"], [2300, "darkOrange"], [2400, "red"], [2600, "darkRed"], [3000, "ruby"]],
    atcoder: [[0, "gray"], [400, "brown"], [800, "green"], [1200, "cyan"], [1600, "blue"],
              [2000, "yellow"], [2400, "orange"], [2800, "red"]],
    nowcoder: [[0, "gray"], [700, "purple"], [1100, "blue"], [1500, "cyan"], [2000, "yellow"],
               [2400, "orange"], [2800, "red"]],
  };

  function draw(tag, attributes, value, parent = svg) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, val] of Object.entries(attributes)) node.setAttribute(key, val);
    if (value !== undefined) node.textContent = value;
    parent.append(node);
    return node;
  }

  function describe(event, previous) {
    const text = [dates.format(event.time * 1000)];
    if (event.rating === undefined) text.push(event.status);
    else {
      text.push("赛后 Rating " + event.rating);
      if (previous !== undefined) {
        const delta = event.rating - previous;
        text.push("涨跌 " + (delta > 0 ? "+" : "") + delta);
      }
    }
    return {name: event.name, text: text.join(" · "), label: [event.name, ...text].join(" · ")};
  }

  function render() {
    const data = series.find(item => String(item.id) === account.value);
    const rated = data.rated;
    const extra = mode.value === "all" ? data.other : [];
    const points = rated.map((event, i) => ({
      event, ...describe(event, rated[i - 1]?.rating ?? event.previous),
    })).concat(extra.map(event => ({event, ...describe(event)})));
    points.sort((a, b) => a.event.time - b.event.time);
    svg.replaceChildren();
    detail.replaceChildren();
    svg.toggleAttribute("hidden", !points.length);
    empty.hidden = Boolean(points.length);
    if (!points.length) {
      empty.textContent = !data.ready ? "同步平台账号后可查看 Rating 曲线。"
        : mode.value === "all" ? "暂无已确认的参赛记录。" : "暂无计分比赛。";
      return;
    }

    const width = canvas.clientWidth;
    const left = 46, right = width - 16, top = 12, bottom = 194;
    const axis = extra.length ? bottom + 24 : bottom;
    svg.setAttribute("viewBox", `0 0 ${width} 252`);
    const first = points[0].event.time, last = points.at(-1).event.time;
    const x = time => first === last ? (left + right) / 2 : left + (time - first) * (right - left) / (last - first);
    const low = rated.reduce((v, row) => Math.min(v, row.rating), Infinity);
    const high = rated.reduce((v, row) => Math.max(v, row.rating), -Infinity);
    const span = rated.length ? Math.max(100, high - low) : 100;
    const rough = span / 4;
    const power = 10 ** Math.floor(Math.log10(rough));
    const step = [1, 2, 5, 10].find(n => n * power >= rough) * power;
    const ymin = rated.length ? Math.floor((low - span * .09) / step) * step : 0;
    const ymax = rated.length ? Math.ceil((high + span * .09) / step) * step : 100;
    const y = rating => bottom - (rating - ymin) * (bottom - top) / (ymax - ymin);
    draw("rect", {x: left, y: top, width: right - left, height: bottom - top, fill: "#f7f9f6"});
    const tiers = rated.length ? bands[data.platform] || [] : [];
    tiers.forEach(([start, color], i) => {
      const y1 = y(Math.min(tiers[i + 1]?.[0] ?? ymax, ymax));
      const y2 = y(Math.max(start, ymin));
      if (y2 > y1) draw("rect", {x: left, y: y1, width: right - left, height: y2 - y1, fill: colors[color]});
    });
    if (rated.length) {
      for (let tick = ymin; tick <= ymax; tick += step) {
        draw("line", {x1: left, x2: right, y1: y(tick), y2: y(tick), class: "rating-grid"});
        draw("text", {x: left - 7, y: y(tick) + 4, "text-anchor": "end"}, tick);
      }
    }
    const count = Math.min(8, Math.max(2, Math.floor((right - left) / 100)));
    let previousDate;
    for (let i = 0; i < count; i++) {
      const time = first + (last - first) * i / (count - 1);
      const label = dates.format(time * 1000);
      if (label === previousDate) continue;
      previousDate = label;
      draw("line", {x1: x(time), x2: x(time), y1: top, y2: axis, class: "rating-grid"});
      const align = first === last ? "middle" : i === 0 ? "start" : i === count - 1 ? "end" : "middle";
      draw("text", {x: x(time), y: axis + 21, "text-anchor": align}, label);
    }
    if (rated.length > 1) {
      draw("polyline", {points: rated.map(p => x(p.time) + "," + y(p.rating)).join(" "), class: "rating-line"});
    }
    let active;
    function select(point) {
      active?.classList.remove("active");
      active = point.node;
      active.classList.add("active");
      detail.replaceChildren();
      if (point.event.url) {
        const link = document.createElement("a");
        link.className = "item-title";
        link.href = point.event.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = point.name + " ↗";
        detail.append(link);
      } else {
        detail.append(document.createTextNode(point.name));
      }
      detail.append(document.createTextNode(" · " + point.text));
    }
    points.forEach((point, i) => {
      const {event, label} = point;
      const scored = event.rating !== undefined;
      const node = draw("g", {transform: `translate(${x(event.time)} ${scored ? y(event.rating) : axis})`,
        tabindex: "0", role: "button", "aria-label": label, class: "rating-point"});
      point.node = node;
      draw("circle", {r: 11, fill: "transparent"}, undefined, node);
      if (scored) draw("circle", {r: 3.8, class: "rating-dot"}, undefined, node);
      else draw("path", {d: "M0 -5 L5 0 0 5 -5 0 Z", class: "rating-mark"}, undefined, node);
      for (const type of ["pointerenter", "focus", "click"]) node.addEventListener(type, () => select(point));
      node.addEventListener("keydown", e => {
        if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
          e.preventDefault();
          points[i + (e.key === "ArrowLeft" ? -1 : 1)]?.node.focus({preventScroll: true});
        } else if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          select(point);
        }
      });
    });
    select(points.at(-1));
  }
  account.value = (series.find(item => item.rated.length) || series.find(item => item.other.length) || series[0]).id;
  account.addEventListener("change", render);
  mode.addEventListener("change", render);
  let width = canvas.clientWidth;
  new ResizeObserver(() => {
    if (width !== canvas.clientWidth) {
      width = canvas.clientWidth;
      render();
    }
  }).observe(canvas);
  render();
})();
