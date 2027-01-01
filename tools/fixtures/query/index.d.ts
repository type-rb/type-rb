import type { ReactNode } from "react";
export declare function Panel(props: { label: string; items: string[] }): ReactNode;
export declare function observe(format: (label: string) => string): void;
export declare function schedule(work: () => void): void;
