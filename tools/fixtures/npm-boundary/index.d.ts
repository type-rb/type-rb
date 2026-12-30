import type { ReactNode } from "react";

export interface Card { name: string; tags: string[] }
export interface Page { data: Card[] }
export interface GridProps { cards: Card[] }
export declare function Grid(props: GridProps): ReactNode;
export declare function Chips(props: { labels: string[] }): ReactNode;
export declare function Badge(props: { width: number; size?: "sm" | "lg"; disabled?: boolean; children?: ReactNode }): ReactNode;
export declare function Action(props: { label: string; onClose: () => void }): ReactNode;
export declare function useCards(): Page;
export declare function useSelection(labels: string[], card: Card, change: () => void): string;
export declare function lookup(): Card;
export declare function observe(card: Card): string;
export declare function append(items: string[]): void;
export declare function describe(items: Card[]): string;
export declare function show(a: string | undefined, b: string | null, c: string | null | undefined): string;
export declare function capture(a: () => string | null, b: () => string | null): string;
export declare function reader(): (item: string | null) => string;
export declare function Choice(props: { make: () => string }): ReactNode;
export declare function Formats(props: { missing: string | undefined; blank: string | null; both: string | null | undefined }): ReactNode;
export declare function onReset(): () => void;
export declare function isReset(fn: () => void): string;
export declare function cacheKeys<T>(filters: T[]): string;
export declare function echoKey<T>(item: T): T;
export type Options = {queryKey: string[]};
export declare function options(): Options;
