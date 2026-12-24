import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  type AssetGraph,
  type AssetInfo,
  type Graph,
  type GraphNodeType,
} from "../api";
import { AssetBubbleGraph } from "../components/AssetBubbleGraph";
import {
  EmptyBlock,
  ErrorBlock,
  Icon,
  LoadingBlock,
  errorMessage,
  formatDateTime,
} from "../components/ui";

export function AssetsPage() {
  const [assets, setAssets] = useState<AssetInfo[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState("");
  const [graph, setGraph] = useState<AssetGraph | null>(null);
  const [graphLoading, setGraphLoading] = useState(false);
  const [graphError, setGraphError] = useState("");
  const [graphNodeId, setGraphNodeId] = useState<string | null>(null);
  const [graphReloadKey, setGraphReloadKey] = useState(0);

  const loadSeqRef = useRef(0);
  const loadAssets = useCallback(async () => {
    const seq = loadSeqRef.current + 1;
    loadSeqRef.current = seq;
    setLoading(true);
    setLoadError("");
    try {
      const response = await api.getAssets();
      if (loadSeqRef.current !== seq) return;
      const list = response.assets ?? [];
      setAssets(list);
      setSelectedId((previous) =>
        list.some((asset) => asset.asset_id === previous)
          ? previous
          : list[0]?.asset_id ?? "",
      );
    } catch (reason) {
      if (loadSeqRef.current !== seq) return;
      setLoadError(errorMessage(reason, "加载资产台账失败"));
    } finally {
      if (loadSeqRef.current === seq) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAssets();
  }, [loadAssets]);

  useEffect(() => {
    if (!selectedId) {
      setGraph(null);
      setGraphError("");
      setGraphLoading(false);
      return;
    }
    let cancelled = false;
    setGraphLoading(true);
    setGraphError("");
    setGraph(null);
    setGraphNodeId(null);
    api
      .getAssetGraph(selectedId)
      .then((result) => {
        if (!cancelled) setGraph(result);
      })
      .catch((reason: unknown) => {
        if (!cancelled) {
          setGraph(null);
          setGraphError(errorMessage(reason, "加载资产关系图失败"));
        }
      })
      .finally(() => {
        if (!cancelled) setGraphLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedId, graphReloadKey]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return assets;
    return assets.filter((asset) =>
      [
        asset.name,
        asset.host,
        asset.services.join(" "),
        asset.technologies.join(" "),
        asset.tags.join(" "),
        asset.findings.join(" "),
      ]
        .join(" ")
        .toLowerCase()
        .includes(q),
    );
  }, [assets, query]);

  const selected = assets.find((asset) => asset.asset_id === selectedId) ?? null;

  const adaptedGraph = useMemo<Graph | null>(() => {
    if (!graph) return null;
    return {
      nodes: (graph.nodes ?? []).map((node) => ({
        ...node,
        type: (node.type as GraphNodeType) || "asset",
      })),
      edges: graph.edges ?? [],
      stats: { evidence_total: graph.evidence_total },
    };
  }, [graph]);

  return (
    <div className="page assets-page">
      <header className="page-head">
        <div>
          <h1>资产台账</h1>
        </div>
        <div className="page-head__actions">
          <button
            type="button"
            className="btn"
            onClick={() => void loadAssets()}
            disabled={loading}
          >
            <Icon name="refresh" size={18} />
            刷新
          </button>
        </div>
      </header>

      {loading ? (
        <LoadingBlock label="正在加载资产台账…" />
      ) : loadError ? (
        <ErrorBlock message={loadError} onRetry={() => void loadAssets()} />
      ) : assets.length === 0 ? (
        <EmptyBlock
          icon="graph"
          title="暂无资产记录"
          detail="运行实时检测并产生资产观察后，资产会自动出现在这里。"
        />
      ) : (
        <div className="assets-layout">
          <aside className="asset-list" aria-label="资产列表">
            <div className="search-box">
              <Icon name="search" size={18} />
              <input
                type="search"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="搜索资产名称、主机、服务或标签"
                aria-label="搜索资产"
              />
            </div>
            <p className="muted asset-list__count">
              共 {assets.length} 个资产
              {query ? `，匹配 ${filtered.length} 个` : ""}
            </p>
            {filtered.length === 0 ? (
              <p className="muted">没有匹配的资产。</p>
            ) : (
              <ul className="asset-items">
                {filtered.map((asset) => {
                  const active = asset.asset_id === selected?.asset_id;
                  return (
                    <li key={asset.asset_id}>
                      <button
                        type="button"
                        className={`asset-item${active ? " is-active" : ""}`}
                        onClick={() => setSelectedId(asset.asset_id)}
                        aria-pressed={active}
                      >
                        <span className="asset-item__name">{asset.name}</span>
                        <span className="asset-item__host">
                          {asset.host || "—"}:{asset.ports.join(",") || "—"}
                        </span>
                        <span className="asset-item__meta">
                          {asset.services.slice(0, 3).join(" · ") || "无服务信息"} ·{" "}
                          {asset.findings.length} 发现 · {asset.evidence_ids.length} 证据
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </aside>

          <div className="asset-main">
            {selected ? (
              <>
                <section className="card asset-detail" aria-labelledby="asset-name">
                  <div className="asset-detail__head">
                    <div>
                      <h2 id="asset-name">{selected.name}</h2>
                      <p className="asset-detail__host">
                        <Icon name="target" size={18} />
                        <code>{selected.host || "—"}</code>
                        {selected.source ? (
                          <span className="pill">{selected.source}</span>
                        ) : null}
                      </p>
                    </div>
                    <span className="muted asset-detail__time">
                      首次发现 {formatDateTime(selected.first_seen)} · 最近观察{" "}
                      {formatDateTime(selected.last_seen)}
                    </span>
                  </div>

                  {selected.tags.length ? (
                    <div className="chips chips--tight">
                      {selected.tags.map((tag) => (
                        <span className="chip" key={tag}>
                          {tag}
                        </span>
                      ))}
                    </div>
                  ) : null}

                  <div className="info-grid info-grid--four">
                    <div>
                      <span>端口</span>
                      <strong>{selected.ports.length ? selected.ports.join(", ") : "—"}</strong>
                    </div>
                    <div>
                      <span>服务</span>
                      <strong>
                        {selected.services.length ? selected.services.join(", ") : "—"}
                      </strong>
                    </div>
                    <div>
                      <span>观察次数</span>
                      <strong>{selected.observation_count}</strong>
                    </div>
                    <div>
                      <span>证据数</span>
                      <strong>{selected.evidence_ids.length}</strong>
                    </div>
                  </div>

                  <div className="detail-grid">
                    <div className="detail-block">
                      <h3>技术栈</h3>
                      <div className="chips chips--tight">
                        {selected.technologies.length ? (
                          selected.technologies.map((item) => (
                            <span className="chip" key={item}>
                              {item}
                            </span>
                          ))
                        ) : (
                          <span className="muted">暂无技术栈信息</span>
                        )}
                      </div>
                    </div>
                    <div className="detail-block">
                      <h3>检测范围</h3>
                      <div className="chips chips--tight">
                        {selected.scope.length ? (
                          selected.scope.map((item) => (
                            <span className="chip" key={item}>
                              {item}
                            </span>
                          ))
                        ) : (
                          <span className="muted">未记录范围</span>
                        )}
                      </div>
                    </div>
                    <div className="detail-block">
                      <h3>发现（{selected.findings.length}）</h3>
                      {selected.findings.length ? (
                        <ul className="plain-list">
                          {selected.findings.map((item, index) => (
                            <li key={`${index}-${item.slice(0, 24)}`}>{item}</li>
                          ))}
                        </ul>
                      ) : (
                        <p className="muted">暂无发现</p>
                      )}
                    </div>
                    <div className="detail-block">
                      <h3>端点（{selected.endpoints.length}）</h3>
                      {selected.endpoints.length ? (
                        <ul className="plain-list plain-list--mono">
                          {selected.endpoints.map((item, index) => (
                            <li key={`${index}-${item}`}>{item}</li>
                          ))}
                        </ul>
                      ) : (
                        <p className="muted">暂无端点</p>
                      )}
                    </div>
                  </div>

                  <div className="detail-block">
                    <h3>证据 ID</h3>
                    <div className="chips chips--tight">
                      {selected.evidence_ids.length ? (
                        selected.evidence_ids.map((item, index) => (
                          <span className="chip chip--mono" key={`${index}-${item}`}>
                            {item}
                          </span>
                        ))
                      ) : (
                        <span className="muted">暂无证据 ID</span>
                      )}
                    </div>
                  </div>
                  {selected.details ? (
                    <div className="detail-block">
                      <h3>详情</h3>
                      <p className="pre-text">{selected.details}</p>
                    </div>
                  ) : null}
                </section>

                <section className="card asset-graph-section" aria-labelledby="asset-graph-title">
                  <div className="section-head">
                    <h2 id="asset-graph-title">资产关系图</h2>
                    {graph ? (
                      <span className="muted">
                        证据总数 {graph.evidence_total} · {graph.nodes.length} 节点 ·{" "}
                        {graph.edges.length} 连线
                      </span>
                    ) : null}
                  </div>
                  <div className="asset-graph-box">
                    <AssetBubbleGraph
                      graph={adaptedGraph}
                      loading={graphLoading}
                      error={graphError}
                      onRetry={() => setGraphReloadKey((key) => key + 1)}
                      selectedId={graphNodeId}
                      onSelect={(node) =>
                        setGraphNodeId(node ? node.id : null)
                      }
                      emptyHint={
                        <EmptyBlock
                          icon="graph"
                          title="暂无关系数据"
                          detail="这个资产还没有可展示的证据关系。"
                        />
                      }
                    />
                  </div>
                  {graph && graph.edges.length > 0 ? (
                    <details className="edge-list">
                      <summary>关系明细（{graph.edges.length}）</summary>
                      <ul>
                        {graph.edges.map((edge, index) => (
                          <li key={`${edge.source}-${edge.target}-${index}`}>
                            <code>{edge.source}</code>
                            <span>{edge.relation}</span>
                            <code>{edge.target}</code>
                          </li>
                        ))}
                      </ul>
                    </details>
                  ) : null}
                </section>
              </>
            ) : (
              <EmptyBlock
              icon="graph"
              title="请选择一个资产"
              detail="从列表选择资产查看详情与关系图。"
            />
            )}
          </div>
        </div>
      )}
    </div>
  );
}
