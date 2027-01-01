document.querySelectorAll(".chart-controls").forEach((form) => {
  form.querySelectorAll("select").forEach((select) => {
    select.addEventListener("change", () => form.requestSubmit());
  });
});

const chartContainer = document.querySelector("#pedigree-chart");

if (chartContainer) {
  const chart = JSON.parse(chartContainer.dataset.chart);
  const svgNamespace = "http://www.w3.org/2000/svg";
  const nodeWidth = 190;
  const nodeHeight = 78;
  const baseHorizontalGap = 44;
  const extraGapPerSharedAnchor = 12;
  const maxExtraHorizontalGap = 64;
  const rowGap = 128;
  const margin = 36;
  const nodeById = new Map(chart.nodes.map((node) => [node.id, node]));
  const rows = chart.generations.map((ids) => ids.map((id) => nodeById.get(id)));

  if (rows[0]) {
    const root = rows[0].find((node) => node.id === chart.rootId);
    const siblings = rows[0]
      .filter((node) => chart.siblings.includes(node.id))
      .sort((first, second) => first.name.localeCompare(second.name));
    const partners = rows[0].filter(
      (node) => node.id !== chart.rootId && chart.partners.includes(node.id),
    );
    const left = siblings.filter((_, index) => index % 2 === 0).reverse();
    const right = siblings.filter((_, index) => index % 2 === 1);
    rows[0] = [...left, root, ...partners, ...right];
  }

  const childIdsByParent = new Map();
  const parentIdsByChild = new Map();
  chart.parentEdges.forEach(([parentId, childId]) => {
    if (!childIdsByParent.has(parentId)) childIdsByParent.set(parentId, []);
    if (!parentIdsByChild.has(childId)) parentIdsByChild.set(childId, []);
    childIdsByParent.get(parentId).push(childId);
    parentIdsByChild.get(childId).push(parentId);
  });
  let largestSharedAnchorGroup = 1;
  for (let generation = 1; generation < rows.length; generation += 1) {
    const previousPositions = new Map(
      rows[generation - 1].map((node, index) => [node.id, index]),
    );
    const relatedIds = (node) =>
      chart.direction === "ancestors"
        ? childIdsByParent.get(node.id) || []
        : parentIdsByChild.get(node.id) || [];
    const sharedAnchorCounts = new Map();
    const centerFor = (node) => {
      const positions = relatedIds(node)
        .map((id) => previousPositions.get(id))
        .filter((index) => index !== undefined);
      if (positions.length === 0) return Number.POSITIVE_INFINITY;
      return positions.reduce((sum, index) => sum + index, 0) / positions.length;
    };
    const centersById = new Map(
      rows[generation].map((node) => [node.id, centerFor(node)]),
    );
    rows[generation].sort((first, second) => {
      const firstCenter = centersById.get(first.id);
      const secondCenter = centersById.get(second.id);
      if (firstCenter !== secondCenter) return firstCenter - secondCenter;
      return (
        first.name.localeCompare(second.name, undefined, { sensitivity: "base" }) ||
        first.id - second.id
      );
    });
    rows[generation].forEach((node) => {
      const center = centersById.get(node.id);
      if (!Number.isFinite(center)) return;
      const key = center.toFixed(3);
      sharedAnchorCounts.set(key, (sharedAnchorCounts.get(key) || 0) + 1);
    });
    sharedAnchorCounts.forEach((count) => {
      largestSharedAnchorGroup = Math.max(largestSharedAnchorGroup, count);
    });
  }

  const horizontalGap =
    baseHorizontalGap +
    Math.min(
      maxExtraHorizontalGap,
      Math.max(0, largestSharedAnchorGroup - 1) * extraGapPerSharedAnchor,
    );
  const width = Math.max(
    720,
    margin * 2 +
      Math.max(
        ...rows.map(
          (row) =>
            row.length * nodeWidth + Math.max(0, row.length - 1) * horizontalGap,
        ),
      ),
  );
  const height =
    margin * 2 + 24 + Math.max(0, rows.length - 1) * rowGap + nodeHeight;
  const svg = document.createElementNS(svgNamespace, "svg");
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("width", "100%");
  svg.setAttribute("height", "100%");
  svg.setAttribute("role", "group");
  svg.setAttribute(
    "aria-label",
    `${chart.direction} pedigree chart of ${nodeById.get(chart.rootId).name}`,
  );
  svg.setAttribute("preserveAspectRatio", "xMidYMid meet");

  const makeElement = (name, attributes) => {
    const element = document.createElementNS(svgNamespace, name);
    Object.entries(attributes).forEach(([key, value]) => {
      element.setAttribute(key, value);
    });
    return element;
  };
  const defs = makeElement("defs", {});
  const avatarClip = makeElement("clipPath", {
    id: "pedigree-avatar-clip",
    clipPathUnits: "objectBoundingBox",
  });
  avatarClip.append(makeElement("circle", { cx: 0.5, cy: 0.5, r: 0.5 }));
  defs.append(avatarClip);
  svg.append(defs);
  const positions = new Map();
  rows.forEach((row, generation) => {
    const rowWidth =
      row.length * nodeWidth + Math.max(0, row.length - 1) * horizontalGap;
    const startX = (width - rowWidth) / 2;
    const y =
      chart.direction === "ancestors"
        ? height - margin - nodeHeight - generation * rowGap
        : margin + 24 + generation * rowGap;
    row.forEach((node, column) => {
      positions.set(node.id, {
        x: startX + column * (nodeWidth + horizontalGap),
        y,
      });
    });
  });

  const parentEdgesByPersonId = new Map();
  chart.parentEdges.forEach(([parentId, childId]) => {
    const parent = positions.get(parentId);
    const child = positions.get(childId);
    if (!parent || !child) return;
    const upper = parent.y <= child.y ? parent : child;
    const lower = parent.y <= child.y ? child : parent;
    const middleY = upper.y + nodeHeight + (lower.y - upper.y - nodeHeight) / 2;
    const edge = makeElement("path", {
      d: `M ${upper.x + nodeWidth / 2} ${upper.y + nodeHeight} V ${middleY} H ${lower.x + nodeWidth / 2} V ${lower.y}`,
      class: "chart-parent-edge",
    });
    svg.append(edge);
    [parentId, childId].forEach((personId) => {
      if (!parentEdgesByPersonId.has(personId)) {
        parentEdgesByPersonId.set(personId, []);
      }
      parentEdgesByPersonId.get(personId).push(edge);
    });
  });

  const siblingPositions = [chart.rootId, ...chart.siblings]
    .map((id) => positions.get(id))
    .filter(Boolean);
  if (siblingPositions.length > 1) {
    const first = siblingPositions[0];
    const barY =
      chart.direction === "ancestors"
        ? first.y - 16
        : first.y + nodeHeight + 16;
    const centers = siblingPositions.map((position) => position.x + nodeWidth / 2);
    svg.append(
      makeElement("path", {
        d: `M ${Math.min(...centers)} ${barY} H ${Math.max(...centers)}`,
        class: "chart-sibling-edge",
      }),
    );
    siblingPositions.forEach((position) => {
      svg.append(
        makeElement("path", {
          d:
            chart.direction === "ancestors"
              ? `M ${position.x + nodeWidth / 2} ${barY} V ${position.y}`
              : `M ${position.x + nodeWidth / 2} ${position.y + nodeHeight} V ${barY}`,
          class: "chart-sibling-edge",
        }),
      );
    });
  }

  chart.partnerEdges.forEach(([firstId, secondId]) => {
    const first = positions.get(firstId);
    const second = positions.get(secondId);
    if (!first || !second) return;
    svg.append(
      makeElement("path", {
        d: `M ${first.x + nodeWidth / 2} ${first.y + nodeHeight / 2} Q ${(first.x + second.x + nodeWidth) / 2} ${(first.y + second.y + nodeHeight) / 2 - 18} ${second.x + nodeWidth / 2} ${second.y + nodeHeight / 2}`,
        class: "chart-partner-edge",
      }),
    );
  });

  chart.nodes.forEach((node) => {
    const position = positions.get(node.id);
    if (!position) return;
    const anchor = makeElement("a", {
      href: `/people/${node.id}/tree?direction=${chart.direction}&generations=${chart.generationLimit}`,
      class: "chart-person-link",
      "aria-label": `Open ${node.name} in the ${chart.direction} chart`,
      tabindex: "0",
    });
    const updateParentEdgeHighlight = () => {
      const isActive = anchor.matches(":hover, :focus");
      (parentEdgesByPersonId.get(node.id) || []).forEach((edge) => {
        edge.classList.toggle("is-highlighted", isActive);
      });
    };
    anchor.addEventListener("mouseenter", updateParentEdgeHighlight);
    anchor.addEventListener("mouseleave", updateParentEdgeHighlight);
    anchor.addEventListener("focus", updateParentEdgeHighlight);
    anchor.addEventListener("blur", updateParentEdgeHighlight);
    const group = makeElement("g", {
      class: `chart-person${node.id === chart.rootId ? " chart-person-root" : ""}`,
    });
    group.append(
      makeElement("rect", {
        x: position.x,
        y: position.y,
        width: nodeWidth,
        height: nodeHeight,
        rx: 9,
      }),
    );
    if (node.photoUrl) {
      group.append(
        makeElement("image", {
          x: position.x + 10,
          y: position.y + 13,
          width: 52,
          height: 52,
          href: node.photoUrl,
          preserveAspectRatio: "xMidYMid slice",
          class: "chart-person-image",
        }),
      );
    } else {
      group.append(
        makeElement("circle", {
          cx: position.x + 36,
          cy: position.y + 39,
          r: 26,
          class: "chart-person-placeholder",
        }),
      );
      const initial = makeElement("text", {
        x: position.x + 36,
        y: position.y + 46,
        class: "chart-person-initial",
        "text-anchor": "middle",
      });
      initial.textContent = node.name.trim().charAt(0).toUpperCase();
      group.append(initial);
    }
    const title = makeElement("title", {});
    title.textContent = node.name;
    group.append(title);
    const name = makeElement("text", {
      x: position.x + 72,
      y: position.y + 27,
      class: "chart-person-name",
      "text-anchor": "start",
    });
    name.textContent = node.name;
    if (node.name.length > 13) {
      name.setAttribute("textLength", nodeWidth - 82);
      name.setAttribute("lengthAdjust", "spacingAndGlyphs");
    }
    group.append(name);

    const details = [node.birth && `Born ${node.birth}`, node.death && `Died ${node.death}`]
      .filter(Boolean)
      .join(" · ");
    const metadata = makeElement("text", {
      x: position.x + 72,
      y: position.y + 52,
      class: "chart-person-meta",
      "text-anchor": "start",
    });
    metadata.textContent =
      details ||
      (chart.siblings.includes(node.id)
        ? "Sibling"
        : chart.partners.includes(node.id)
          ? "Partner"
          : "");
    if (metadata.textContent.length > 14) {
      metadata.setAttribute("textLength", nodeWidth - 82);
      metadata.setAttribute("lengthAdjust", "spacingAndGlyphs");
    }
    group.append(metadata);
    anchor.append(group);
    svg.append(anchor);
  });

  chartContainer.replaceChildren(svg);
  if (
    chart.parentEdges.length === 0 &&
    chart.siblings.length === 0 &&
    chart.partnerEdges.length === 0
  ) {
    const note = document.createElement("p");
    note.className = "muted chart-note";
    note.textContent =
      chart.direction === "ancestors"
        ? "No recorded ancestors for this person."
        : "No recorded descendants for this person.";
    chartContainer.after(note);
  }

  const zoomIn = document.querySelector("#chart-zoom-in");
  const zoomOut = document.querySelector("#chart-zoom-out");
  const resetView = document.querySelector("#chart-reset-view");
  const zoomLevel = document.querySelector("#chart-zoom-level");
  const baseViewBox = { x: 0, y: 0, width, height };
  let viewBox = { ...baseViewBox };
  let zoom = 1;
  let panStart = null;
  const updateViewBox = () => {
    svg.setAttribute(
      "viewBox",
      `${viewBox.x} ${viewBox.y} ${viewBox.width} ${viewBox.height}`,
    );
  };
  const updateZoom = (nextZoom) => {
    zoom = Math.min(5, Math.max(0.25, nextZoom));
    const centerX = viewBox.x + viewBox.width / 2;
    const centerY = viewBox.y + viewBox.height / 2;
    viewBox.width = baseViewBox.width / zoom;
    viewBox.height = baseViewBox.height / zoom;
    viewBox.x = centerX - viewBox.width / 2;
    viewBox.y = centerY - viewBox.height / 2;
    updateViewBox();
    if (zoomLevel) zoomLevel.textContent = `${Math.round(zoom * 100)}%`;
  };

  if (zoomIn) zoomIn.addEventListener("click", () => updateZoom(zoom * 1.25));
  if (zoomOut) zoomOut.addEventListener("click", () => updateZoom(zoom / 1.25));
  if (resetView) {
    resetView.addEventListener("click", () => {
      zoom = 1;
      viewBox = { ...baseViewBox };
      updateViewBox();
      if (zoomLevel) zoomLevel.textContent = "100%";
    });
  }
  svg.addEventListener("contextmenu", (event) => event.preventDefault());
  svg.addEventListener("pointerdown", (event) => {
    if (event.button !== 2) return;
    event.preventDefault();
    const bounds = svg.getBoundingClientRect();
    panStart = {
      pointerId: event.pointerId,
      clientX: event.clientX,
      clientY: event.clientY,
      viewBox: { ...viewBox },
      boundsWidth: bounds.width,
      boundsHeight: bounds.height,
    };
    svg.setPointerCapture(event.pointerId);
    svg.classList.add("is-panning");
  });
  svg.addEventListener("pointermove", (event) => {
    if (!panStart || event.pointerId !== panStart.pointerId) return;
    viewBox.x =
      panStart.viewBox.x -
      ((event.clientX - panStart.clientX) * panStart.viewBox.width) /
        panStart.boundsWidth;
    viewBox.y =
      panStart.viewBox.y -
      ((event.clientY - panStart.clientY) * panStart.viewBox.height) /
        panStart.boundsHeight;
    updateViewBox();
  });
  const stopPanning = (event) => {
    if (!panStart || event.pointerId !== panStart.pointerId) return;
    if (svg.hasPointerCapture(event.pointerId)) {
      svg.releasePointerCapture(event.pointerId);
    }
    panStart = null;
    svg.classList.remove("is-panning");
  };
  svg.addEventListener("pointerup", stopPanning);
  svg.addEventListener("pointercancel", stopPanning);
}
