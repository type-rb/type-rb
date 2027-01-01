const React = require("react");
const { useQueryClient } = require("@tanstack/react-query");

exports.observe = format => { globalThis.formatLabel = format; };
exports.schedule = work => { globalThis.pending = work(); };

exports.Panel = function Panel({ label, items }) {
  const client = useQueryClient();
  globalThis.framesSeen.push([label, ...items]);
  if (globalThis.framesSeen.length > 20) throw new Error("render loop");
  const reload = () => {
    globalThis.reload = client.invalidateQueries({ queryKey: ["todos"] });
  };
  return React.createElement("section", null,
    React.createElement("p", null, label),
    React.createElement("ul", null, items.map(title => React.createElement("li", { key: title }, title))),
    React.createElement("button", { onClick: reload }, "Reload"));
}
