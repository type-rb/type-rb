const React = require("react");
const h = React.createElement;
const file = new File(["abc"], "sky.txt");
const unreadable = new File([], "empty.txt");
unreadable.arrayBuffer = async () => { throw new Error("read denied"); };
const binary = new File(["x"], "binary.dat");
binary.text = async () => { throw new Error("text denied"); };
exports.original = value => value === file ? "same" : "different";
exports.caption = function(options) {
  return arguments.length ? options.text : "empty";
};
exports.Ribbon = props => {
  if (!props.children) return h("i", {}, Object.hasOwn(props, "aria-label") ? "present" : "absent");
  if (React.Children.only(props.children).type !== exports.Ribbon.Mark) throw new Error("wrong child type");
  return props.children;
};
exports.Ribbon.Mark = React.memo(React.forwardRef(function Mark(props, ref) {
  React.useEffect(() => { if (props.onPick) globalThis.mounts++; }, []);
  if (!props.onPick) return h("aside", {}, props.tone);
  return h("form", {id: "send", onSubmit: props.onSend, ref},
    h("button", {id: "pick", type: "button", "aria-label": props["aria-label"], onClick: props.onPick}, props.tone),
    h("button", {id: "clear", type: "button", onClick: props.onClear}, "clear"),
    h("button", {id: "denied", type: "button", onClick: () => props.onFile(unreadable)}, "denied"),
    h("button", {id: "binary", type: "button", onClick: () => props.onFile(binary)}, "binary"),
    h("button", {id: "file", type: "button", onClick: () => props.onFile(file)}, "file"));
}));
exports.Auto = props => h("em", {}, props["aria-label"]);
exports.actions = () => [null, () => "echo"];
exports.invoke = values => values[0] === null ? values[1]() : "unexpected";
exports.legend = (left, right) => h("strong", {}, left + ":" + right);
exports.rotate = input => {
  if (!(input instanceof Uint8Array)) throw new TypeError("expected bytes");
  return Uint8Array.of(input[1], input[2], input[0]);
};
exports.Log = class {
  constructor(prefix) { this.value = prefix; }
  append(options) { this.value += options.text; return this; }
  join(parts) { return this.value + parts.join(""); }
};
