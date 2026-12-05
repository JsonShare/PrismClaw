import type { Root } from 'mdast';

export declare function parseMarkdownDocument(source: string): Root;
export declare function unclosedMarkdownFenceOffset(content: string): number | null;
