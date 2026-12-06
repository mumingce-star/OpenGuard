import type { ExpressionNode } from "../services/rulesWorkbench";

function SyntaxBranch({ node }: { node: ExpressionNode }) {
  return <li className="og-v32-syntax-branch" data-kind={node.kind}>
    {node.kind === "term" ? <>
      <strong><code>{node.license_id}</code></strong>
      {node.exception && <div className="og-v32-syntax-exception" data-allowed={node.exception_allowed}>
        <code>WITH {node.exception}</code>
        <span className="og-v32-tag" data-tone={node.exception_allowed ? "ok" : "error"}>
          {node.exception_allowed ? "白名单内" : "未列入白名单"}
        </span>
      </div>}
    </> : <>
      <strong className="og-v32-syntax-operator">{node.kind.toUpperCase()}</strong>
      <ul>{node.children.map((child, index) => <SyntaxBranch key={index} node={child} />)}</ul>
    </>}
  </li>;
}
export function SpdxSyntaxTree({ ast }: { ast: ExpressionNode }) {
  return <section className="og-v32-syntax" aria-label="SPDX 结构化语法树">
    <h3>条款组合语法树</h3>
    <p>WITH 白名单仅验证语法收录。具体组合仍需核对兼容评估。</p>
    <ul><SyntaxBranch node={ast} /></ul>
  </section>;
}
