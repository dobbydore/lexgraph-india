export interface GraphNodeData {
  node_id: string;
  node_type: string;
  slug: string;
  code_label: string;
  title: string;
  citation: string | null;
  status: string;
  authority_score: number;
  parent_id: string | null;
  instrument_id: string | null;
  canonical_path: string;
  has_subclauses: boolean;
}

export interface GraphEdgeData {
  source_id: string;
  target_id: string;
  rel_type: string;
  label: string | null;
  review_state: string;
}

export interface PublicGraphData {
  release_id: string | null;
  nodes: GraphNodeData[];
  edges: GraphEdgeData[];
}

export function safeElementId(nodeId: string): string {
  return nodeId.replace(/[^A-Za-z0-9_-]/g, "_");
}
