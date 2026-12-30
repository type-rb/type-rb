"""Use protocol v2 declarations to render a compound component."""
import argparse
import re
import runpy
import shutil
import subprocess
import tempfile
from pathlib import Path

helpers = runpy.run_path(str(Path(__file__).with_name("native-npm-boundary-test.py")))
FIXTURE = helpers["FIXTURES"] / "npm-components"


def declarations():
    def named(name):
        return dict(kind="named", name=name)

    def props(name, fields):
        return dict(kind="record", type=named(name),
                    fields=[dict(name=k, type=v, optional=True) for k, v in fields.items()])

    def callback(name):
        return dict(kind="function", name="Function", arguments=[named(name), dict(kind="void", name="Void")])

    def component(name, required=1):
        return dict(kind="component", type=named("ReactNode"), parameters=[named(name)], required=required)

    string = dict(kind="string", name="String")
    binary = dict(kind="bytes", name="Bytes")
    label = {"aria-label": string}
    tones = dict(kind="union", name="Union",
                 arguments=[dict(kind="string_literal", name=f'"{tone}"') for tone in ("warm", "cool", "bright", "neutral")])
    fields = dict(label, tone=tones, onPick=callback("MouseEvent"), onSend=callback("FormEvent"),
                  onFile=callback("File"), onClear=dict(kind="function", name="Function",
                                                        arguments=[dict(kind="void", name="Void")]))
    actions = dict(kind="array", name="Array", arguments=[
        dict(kind="function", name="Function", arguments=[string], nullable=True)])
    def method(result, *args):
        return dict(kind="function", type=result, parameters=list(args), required=len(args))

    items = dict(kind="array", name="Array", arguments=[string])
    return dict(Log=dict(kind="class", type=named("Log"), parameters=[string], required=1,
                         instanceMembers=dict(append=method(named("Reader"), named("Options")))),
                Reader=dict(kind="interface", type=named("Reader"),
                            instanceMembers=dict(join=method(string, items))),
                Ribbon=dict(component("RibbonProps", 0), members=dict(Mark=component("MarkProps"))),
                RibbonProps=props("RibbonProps", dict(label, children=named("ReactNode"))), MarkProps=props("MarkProps", fields),
                Options=dict(kind="record", type=named("Options"), fields=[dict(name="text", type=string)]),
                legend=dict(kind="function", type=named("ReactNode"), parameters=[string, string], required=2),
                rotate=dict(kind="function", type=binary, parameters=[binary], required=1),
                caption=dict(kind="function", type=string, parameters=[named("Options")], required=0),
                actions=dict(kind="function", type=actions),
                invoke=dict(kind="function", type=string, parameters=[actions], required=1),
                original=dict(kind="function", type=string, parameters=[named("File")], required=1))


def completion(app, compiler, source):
    lsp = runpy.run_path(str(Path(__file__).with_name("native-lsp-test.py")))
    text = source.read_text()
    doc = dict(uri=source.as_uri())
    with lsp["server"]([compiler, "lsp", "--config", app / "trbconfig.jsonc"], app) as client:
        client.request("initialize", {"capabilities": {}}, 1)
        client.send("initialized", {})
        client.send("textDocument/didOpen", {"textDocument": dict(doc, version=1, languageId="trb", text=text)})
        client.diagnostics(doc["uri"], 1, nonempty=False)
        position = lsp["document_point"](text, text.index("<Banner>"))
        response = client.request("textDocument/completion", {"textDocument": doc, "position": position}, 2)
        details = {item["label"]: item["detail"] for item in response["items"]}
        assert details.get("Banner") == "Ribbon(RibbonProps = ...): ReactNode", details
        assert details.get("caption") == "caption(Options = ...): String", details


def screen(root, compiler, native):
    app = helpers["project"](root, "native" if native else "reference")
    shutil.copy(FIXTURE / "app.trb", app / "src")
    shutil.copy(FIXTURE / "render.cjs", app)
    helpers["build"](app, compiler, native)
    result = helpers["run"](app, "node", "render.cjs")
    source = app / "src/app.trb"
    if native:
        completion(app, compiler, source)
        bundle = (app / "build/trb/entry/application/bundle.tsx").read_text()
        # Both the variable and literal have a single scalar representation.
        tones = re.findall(r'\["tone"\]: (\(v[0-9]+ === null [^,]+)', bundle)
        assert len(tones) == 2 and all("[0][0] ===" not in value for value in tones), tones
    for name, expression in [
        ("Ribbon", '<Ribbon.Mark tone="cold" />'),
        ("Ribbon", '<Ribbon.Mark onPick="bad" />'),
        ("Ribbon", '<Ribbon.Missing />'),
        ("Auto", '<Auto special="bad" />'),
        ("caption", "<p>{caption(nil)}</p>"),
        ("Reader", '<p>{Reader.new().join(["a"])}</p>'),
    ]:
        source.write_text(f'import {{ ReactNode }} from trb/platform/typescript/react\n'
                          f'import {{ {name} }} from "demo-board"\n'
                          f'def App(): ReactNode\n    return {expression}\nend\n')
        error = subprocess.run([compiler, "check"], cwd=app, capture_output=True, text=True, timeout=30)
        assert error.returncode == 1 and "app.trb:4:" in error.stderr, (expression, error)
        if "special" in expression:
            assert "special" in error.stderr and "symbol" in error.stderr, error
        if native and "tone=" in expression:
            assert '"warm"' in error.stderr and '"cool"' in error.stderr, error
    print(app.name, result)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("compiler", type=Path)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        helpers["prepare"](root)
        for name in ("index.d.ts", "index.cjs"):
            shutil.copy(FIXTURE / name, root / "node_modules/demo-board")
        helpers["save"](root / "adapter/declarations.json",
                        dict(protocolVersion=2, modules={"demo-board": {"exports": declarations()}}))
        ref = screen(root, args.reference.resolve(), False) if args.reference else None
        actual = screen(root, args.compiler.resolve(), True)
        assert ref is None or actual == ref


if __name__ == "__main__":
    main()
