export const TOPICS = [
  'delivery',
  'pickup',
  'payment',
  'ordering',
  'returns',
  'food_safety',
  'general',
] as const;

export type KnowledgeTopic = (typeof TOPICS)[number];

export const TOPIC_LABELS: Record<KnowledgeTopic, string> = {
  delivery: 'Delivery',
  pickup: 'Pickup',
  payment: 'Payment',
  ordering: 'Ordering',
  returns: 'Returns',
  food_safety: 'Food safety',
  general: 'General',
};

export const TOPIC_COLORS: Record<KnowledgeTopic, string> = {
  delivery: '#3b82f6',
  pickup: '#06b6d4',
  payment: '#f59e0b',
  ordering: '#8b5cf6',
  returns: '#10b981',
  food_safety: '#ec4899',
  general: '#71717a',
};

export function normalizeTopic(topic: string): KnowledgeTopic {
  return (TOPICS as readonly string[]).includes(topic) ? (topic as KnowledgeTopic) : 'general';
}

export type ProductFactKey = 'gluten_free' | 'contains_nuts' | 'halal';

export const FACT_LABELS: Record<ProductFactKey, string> = {
  gluten_free: 'Gluten-free',
  contains_nuts: 'Contains nuts',
  halal: 'Halal',
};
