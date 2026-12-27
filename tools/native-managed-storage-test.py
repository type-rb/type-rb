#!/usr/bin/env python3
"""Compare the emitted managed heap with an independent model of its contents.

QBE loads and stores are not sanitizer-instrumented. The probe guards every page
and large block, records what each live object must contain, and derives liveness,
accounting and page retention without using the collector's own structures.
"""
import argparse
from pathlib import Path
import re
import subprocess
import tempfile

parser = argparse.ArgumentParser()
parser.add_argument('--qbe', type=Path, required=True)
parser.add_argument('--compiler', type=Path, required=True)
args = parser.parse_args()
# Test actual emitted code so named bounds and emitter helpers cannot diverge
# from the production runtime through a test-only string-literal parser.
with tempfile.TemporaryDirectory(prefix='native-storage-emission-') as temporary:
    source = Path(temporary) / 'main.trb'
    source.write_text('def main()\nputs("storage")\nend\n')
    emitted = subprocess.run([str(args.compiler.resolve()), 'emit-qbe', str(source)],
                             check=True, capture_output=True, timeout=30)
    assert not emitted.stderr, emitted
    decoded = emitted.stdout.decode()

GUARDED = ['trbn_heap_page', 'trbn_heap_large_new', 'trbn_heap_sweep_large', 'trbn_heap_trim']
PLAIN = ['trbn_heap_refill', 'trbn_heap_release', 'trbn_heap_sweep_page', 'trbn_heap_sweep_class',
         'trbn_gc_sweep', 'trbn_gc_alloc', 'trbn_gc_cell', 'trbn_gc_update_peak', 'trbn_gc_mark',
         'trbn_gc_mark_grow', 'trbn_gc_enqueue', 'trbn_gc_scan_fixed', 'trbn_gc_scan_array',
         'trbn_array_backing_new', 'trbn_array_backing_release', 'trbn_array_backing_free_chain',
         'trbn_array_backing_flush']
DATA = ['trbn_heap_free', 'trbn_heap_ready', 'trbn_heap_pages', 'trbn_heap_spare', 'trbn_heap_large',
        'trbn_desc_string', 'trbn_desc_array_scalar', 'trbn_desc_array_managed',
        'trbn_allocation_error', 'trbn_array_backing_cache']
bodies = []
for name in DATA:
    rows = re.findall(r'^data \$' + name + r' = [^\n]+', decoded, re.M)
    assert len(rows) == 1, name
    bodies.append('export ' + rows[0])
for name in GUARDED + PLAIN:
    matches = re.findall(r'^function (?:l )?\$' + name + r'\([^\n]*\) \{.*?^\}', decoded, re.M | re.S)
    assert len(matches) == 1, name
    body = matches[0]
    if name in GUARDED:
        body = body.replace('call $malloc(', 'call $guard_malloc(').replace('call $free(', 'call $guard_free(')
    bodies.append('export ' + body)
observer = r'''
#include <assert.h>
#include <setjmp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
extern uintptr_t *trbn_gc_alloc(void *, int64_t, int64_t), *trbn_gc_cell(void *, int64_t);
extern void trbn_gc_sweep(void), trbn_gc_mark(void *), trbn_heap_trim(void);
extern void *trbn_array_backing_new(void);
extern void trbn_array_backing_flush(void);
extern uintptr_t trbn_heap_pages[31], trbn_heap_free[31], trbn_heap_spare, trbn_heap_large;
extern uintptr_t trbn_desc_string[2], trbn_desc_array_scalar[2], trbn_desc_array_managed[2];
extern uintptr_t trbn_array_backing_cache[3];
int64_t trbn_gc_heap_bytes, trbn_gc_heap_target, trbn_gc_reclaimed_bytes, trbn_gc_peak_heap_bytes;
int64_t trbn_gc_temp_count, trbn_gc_temp_capacity;
void **trbn_gc_temp_data;
#define LIMIT 6000
#define BLOCKS 4096
#define PAGE_BYTES 16384
#define MAX_PAYLOAD 240
enum { FIXED, STRING, ARRAY };
struct block { unsigned char *base; size_t size; };
struct object {
    uintptr_t *at, *backing;
    size_t payload, capacity, skipped;
    unsigned kind, managed, keep;
    uintptr_t word;
};
static struct block blocks[BLOCKS];
static struct object objects[LIMIT];
static uintptr_t fixed[600][3 + 2], literal[4];
static size_t allocations, releases;
static int fail_allocation, collections;
static jmp_buf failure;
static uint32_t state = 7;
static unsigned roll(unsigned n) { state = state * 1664525u + 1013904223u; return (state >> 8) % n; }
void trbn_fatal(const char *message, int64_t size) {
    assert(size == 26 && !memcmp(message, "panic: allocation failed\n", 25)); longjmp(failure, 1);
}
void trbn_gc_temp_grow(void *object, int64_t count, int64_t capacity) {
    trbn_gc_temp_capacity = capacity ? capacity * 2 : 8;
    trbn_gc_temp_data = realloc(trbn_gc_temp_data, trbn_gc_temp_capacity * sizeof(void *));
    trbn_gc_temp_data[count] = object; trbn_gc_temp_count = count + 1;
}
void trbn_gc_collect(int automatic) { assert(automatic == 1); ++collections; }
static void guard(struct block *b) {
    for (int i = 0; i < 32; ++i) assert(b->base[i - 32] == 0xd7 && b->base[b->size + i] == 0xd7);
}
void *guard_malloc(size_t size) {
    if (fail_allocation) return NULL;
    unsigned char *raw = malloc(size + 64); assert(raw);
    memset(raw, 0xd7, size + 64); memset(raw + 32, 0xa5, size);
    for (unsigned i = 0; i < BLOCKS; ++i) if (!blocks[i].base) {
        blocks[i] = (struct block){raw + 32, size}; ++allocations; return raw + 32;
    }
    abort();
}
void guard_free(void *pointer) {
    for (unsigned i = 0; i < BLOCKS; ++i) if (blocks[i].base == pointer) {
        guard(&blocks[i]); memset(blocks[i].base, 0xdd, blocks[i].size);
        free(blocks[i].base - 32); blocks[i].base = NULL; ++releases; return;
    }
    abort(); /* Reject an interior, stale or duplicate release. */
}
static size_t accounted(struct object *o) { return 16 + o->payload + (o->backing ? o->capacity * 8 : 0); }
static uintptr_t *descriptor(struct object *o) {
    if (o->kind == STRING) return trbn_desc_string;
    if (o->kind == ARRAY) return o->managed ? trbn_desc_array_managed : trbn_desc_array_scalar;
    return fixed[o->payload / 8];
}
/* Fixed cells reference through their first words; the last holds a number. */
static void put(unsigned index, unsigned kind, size_t payload, int direct) {
    struct object *o = &objects[index]; assert(!o->at);
    *o = (struct object){.kind = kind, .payload = payload, .word = index * 2654435761u + 1};
    int64_t before = trbn_gc_heap_bytes, roots = trbn_gc_temp_count;
    /* Callers select the short entry only for payloads which have a class. */
    if (direct && payload <= MAX_PAYLOAD) {
        o->at = trbn_gc_cell(descriptor(o), payload);
        assert(trbn_gc_temp_count - roots <= 1); trbn_gc_temp_count = roots;
        memset(o->at + 1, 0, payload);
    } else {
        o->at = trbn_gc_alloc(descriptor(o), payload, 0);
        assert(trbn_gc_temp_count == roots + 1 && trbn_gc_temp_data[roots] == o->at); trbn_gc_temp_count = roots;
        size_t zeroed = kind == STRING ? 16 : payload;
        for (size_t i = 0; i < zeroed; ++i) assert(((unsigned char *)(o->at + 1))[i] == 0);
    }
    assert(o->at[0] == (uintptr_t)descriptor(o) && (uintptr_t)o->at % 8 == 0);
    assert(trbn_gc_heap_bytes == before + 16 + (int64_t)payload);
    if (kind == STRING) {
        o->at[1] = o->at[2] = payload - 17; memset(o->at + 3, (int)(o->word & 0xff), payload - 16);
    } else if (kind == FIXED && payload) o->at[payload / 8] = o->word;
}
static void array(unsigned index, size_t capacity, size_t skipped, int managed) {
    struct object *o = &objects[index]; assert(!o->at);
    *o = (struct object){.kind = ARRAY, .payload = 32, .managed = managed, .capacity = capacity, .skipped = skipped};
    o->at = trbn_gc_alloc(descriptor(o), 32, 0); trbn_gc_temp_count = 0;
    if (!capacity) return;
    o->backing = capacity == 4 ? trbn_array_backing_new() : calloc(capacity, 8); assert(o->backing);
    o->at[1] = o->at[2] = capacity - skipped;
    o->at[3] = (uintptr_t)(o->backing + skipped); o->at[4] = (uintptr_t)o->backing;
    trbn_gc_heap_bytes += (int64_t)capacity * 8;
}
static int by_address(const void *a, const void *b) {
    uintptr_t x = (uintptr_t)(*(struct object **)a)->at, y = (uintptr_t)(*(struct object **)b)->at;
    return (x > y) - (x < y);
}
/* Survivors are intact, disjoint and inside guarded storage of their class. */
static void check(void) {
    static struct object *order[LIMIT];
    size_t count = 0, bytes = 0, occupied = 0, spare = 0, live_blocks = 0;
    for (unsigned i = 0; i < LIMIT; ++i) if (objects[i].at) {
        struct object *o = &objects[i]; order[count++] = o; bytes += accounted(o);
        assert(o->at[0] == (uintptr_t)descriptor(o)); /* No mark remains. */
        if (o->kind == STRING) {
            assert(o->at[1] == o->payload - 17);
            for (size_t b = 16; b < o->payload; ++b) assert(((unsigned char *)(o->at + 1))[b] == (o->word & 0xff));
        } else if (o->kind == FIXED && o->payload) assert(o->at[o->payload / 8] == o->word);
        else if (o->backing) assert(o->at[4] == (uintptr_t)o->backing);
    }
    assert(trbn_gc_heap_bytes == (int64_t)bytes);
    qsort(order, count, sizeof *order, by_address);
    for (uintptr_t *page = (uintptr_t *)trbn_heap_spare; page; page = (uintptr_t *)*page) ++spare;
    for (unsigned b = 0; b < BLOCKS; ++b) if (blocks[b].base) {
        struct block *block = &blocks[b]; guard(block); ++live_blocks;
        uintptr_t first = (uintptr_t)block->base, last = first + block->size, end = 0;
        size_t low = 0, high = count, inside = 0;
        while (low < high) { size_t m = (low + high) / 2; if ((uintptr_t)order[m]->at < first) low = m + 1; else high = m; }
        for (; low < count && (uintptr_t)order[low]->at < last; ++low, ++inside) {
            struct object *o = order[low]; uintptr_t at = (uintptr_t)o->at;
            assert(at >= end); end = at + 8 + o->payload; assert(end <= last);
            if (o->payload > MAX_PAYLOAD) { assert(block->size == o->payload + 16 && at == first + 8); continue; }
            size_t stride = ((o->payload + 7) & ~(size_t)7) + 8;
            assert(block->size == PAGE_BYTES && ((uintptr_t *)first)[5] == stride);
            assert(at >= first + 64 && (at - first - 64) % stride == 0);
        }
        if (inside) ++occupied;
    }
    assert(allocations - releases == live_blocks);
    assert(live_blocks == occupied + spare); /* Empty pages are only spares. */
}
static size_t sweep(void) {
    size_t reclaimed = 0;
    int64_t before = trbn_gc_heap_bytes, swept = trbn_gc_reclaimed_bytes;
    for (unsigned i = 0; i < LIMIT; ++i) if (objects[i].at && !objects[i].keep) {
        reclaimed += accounted(&objects[i]); objects[i].at = NULL;
    }
    trbn_gc_sweep();
    assert(trbn_gc_peak_heap_bytes >= before);
    assert(trbn_gc_reclaimed_bytes == swept + (int64_t)reclaimed);
    for (unsigned i = 0; i < LIMIT; ++i) objects[i].keep = 0;
    check();
    return reclaimed;
}
static void keep(unsigned index) { objects[index].keep = 1; trbn_gc_mark(objects[index].at); }
static void empty(void) {
    sweep(); assert(trbn_gc_heap_bytes == 0 && !trbn_heap_large);
    trbn_heap_trim(); check(); assert(allocations == releases);
    for (unsigned i = 0; i < 31; ++i) assert(!trbn_heap_pages[i] && !trbn_heap_free[i]);
}
/* Follow the model's own edges, never the emitted mark bits. */
static void reach(unsigned (*edges)[4], unsigned root) {
    static unsigned pending[LIMIT * 4 + 1]; size_t count = 0; pending[count++] = root;
    while (count) {
        unsigned i = pending[--count]; if (objects[i].keep) continue;
        objects[i].keep = 1;
        if (objects[i].kind == STRING || (objects[i].kind == ARRAY && !objects[i].managed)) continue;
        for (unsigned e = 0; e < 4; ++e) if (edges[i][e]) pending[count++] = edges[i][e] - 1;
    }
}
static void graph(unsigned count, unsigned roots) {
    static unsigned edges[LIMIT][4]; memset(edges, 0, sizeof edges);
    for (unsigned i = 0; i < count; ++i) switch (roll(5)) {
        case 0: put(i, STRING, 17 + roll(300), 0); break;
        case 1: array(i, roll(2) ? 4 : 9, roll(2), (int)roll(2)); break;
        default: put(i, FIXED, 16 + 8 * roll(40), (int)roll(2));
    }
    for (unsigned i = 0; i < count; ++i) {
        struct object *o = &objects[i]; unsigned slots = o->kind == ARRAY ? 3 : o->kind == STRING ? 0 : o->payload > 16 ? 2 : 1;
        for (unsigned e = 0; e < slots; ++e) {
            unsigned target = roll(count + 2);
            uintptr_t reference = target < count ? (uintptr_t)objects[target].at : target == count ? (uintptr_t)literal : 0;
            if (o->kind == ARRAY) ((uintptr_t *)o->at[3])[e] = reference; else o->at[1 + e] = reference;
            edges[i][e] = target < count ? target + 1 : 0;
        }
    }
    for (unsigned r = 0; r < roots; ++r) {
        unsigned root = roll(count); reach(edges, root); trbn_gc_mark(objects[root].at);
    }
    trbn_gc_mark(NULL); trbn_gc_mark(literal);
    sweep(); assert(!literal[0]); empty();
}
int main(void) {
    trbn_gc_heap_target = INT64_MAX;
    /* The descriptor names up to two references at the start of the payload. */
    for (size_t i = 0; i < 600; ++i) { fixed[i][0] = 1; fixed[i][1] = i > 2 ? 2 : i > 1; fixed[i][2] = i * 8; fixed[i][3] = 8; fixed[i][4] = 16; }
    /* Every byte size across the class boundary, through full, partial and
       empty pages, and reuse of recycled cells before new pages. */
    for (size_t payload = 17; payload <= 260; ++payload) {
        unsigned capacity = (unsigned)((PAGE_BYTES - 64) / (((payload + 7) & ~(size_t)7) + 8)), count = capacity * 3 + 1;
        size_t before = allocations;
        for (unsigned i = 0; i < count; ++i) put(i, STRING, payload, 0);
        check(); assert(allocations - before == (payload <= MAX_PAYLOAD ? 4 : count));
        for (unsigned i = 0; i < count; i += 2) keep(i);
        sweep(); before = allocations;
        for (unsigned i = 1; i < count; i += 2) put(i, STRING, payload, 0);
        check(); assert(payload > MAX_PAYLOAD || allocations == before);
        for (unsigned i = capacity; i < capacity * 2; ++i) keep(i);
        sweep(); empty();
    }
    for (size_t payload = 0; payload <= 512; payload += 8) {
        for (unsigned i = 0; i < 500; ++i) put(i, FIXED, payload, i % 3);
        check(); empty();
    }
    /* Mixed classes with survivors of every density. */
    for (unsigned round = 0; round < 16; ++round) {
        for (unsigned i = 0; i < 1500; ++i) if (!objects[i].at) {
            if (i % 7 == 0) array(i, i % 2 ? 4 : 11, i % 3 == 0, 0);
            else if (i % 3) put(i, FIXED, 8 * (1 + roll(60)), 0); else put(i, STRING, 17 + roll(700), 0);
        }
        check();
        for (unsigned i = 0; i < 1500; ++i) if (roll(16) < round) keep(i);
        sweep();
    }
    empty();
    for (unsigned i = 0; i < 24; ++i) graph(40 + i * 60, 1 + roll(9));
    /* One long chain and one wide fan outgrow the inline mark worklist. */
    for (unsigned i = 0; i < 5000; ++i) { put(i, FIXED, 16, 1); if (i) objects[i].at[1] = (uintptr_t)objects[i - 1].at; }
    array(5000, 5000, 0, 1);
    for (unsigned i = 0; i < 5000; ++i) { objects[5000].backing[i] = (uintptr_t)objects[4999 - i].at; objects[i].keep = 1; }
    keep(5000); assert(sweep() == 0);
    for (unsigned i = 0; i < 5000; ++i) objects[i].keep = 1;
    keep(4999); assert(sweep() == 48 + 5000 * 8); empty();
    /* Both entries collect exactly when the target would be exceeded. */
    for (int direct = 0; direct < 2; ++direct) {
        put(0, FIXED, 24, 0); collections = 0;
        trbn_gc_heap_target = trbn_gc_heap_bytes + 40; put(1, FIXED, 24, direct); assert(collections == 0);
        trbn_gc_heap_target = trbn_gc_heap_bytes + 39; put(2, FIXED, 24, direct); assert(collections == 1);
        trbn_gc_heap_target = trbn_gc_heap_bytes + 40 + 7;
        trbn_gc_alloc(fixed[3], 24, 8); assert(collections == 2);
        trbn_gc_heap_bytes -= 40; trbn_gc_temp_count = 0; trbn_gc_heap_target = INT64_MAX;
        trbn_gc_sweep(); trbn_gc_heap_bytes = 0; trbn_gc_reclaimed_bytes = 0;
        for (unsigned i = 0; i < 3; ++i) objects[i].at = NULL;
        empty();
    }
    /* Recycled cells need no system storage; a new page or block reports it. */
    put(0, FIXED, 24, 0); put(1, FIXED, 24, 0); keep(0); sweep(); fail_allocation = 1;
    put(1, FIXED, 24, 1); check();
    int64_t sizes[] = {32, 248, 8192, INT64_MAX - 32, -1};
    for (unsigned i = 0; i < 5; ++i) {
        int64_t before = trbn_gc_heap_bytes;
        if (!setjmp(failure)) { trbn_gc_alloc(trbn_desc_string, sizes[i], 0); abort(); }
        trbn_gc_heap_bytes = before; trbn_gc_temp_count = 0; check();
    }
    fail_allocation = 0; empty();
    assert(trbn_array_backing_cache[1] > 0); trbn_array_backing_flush();
    assert(!trbn_array_backing_cache[0] && !trbn_array_backing_cache[1] && !trbn_array_backing_cache[2]);
    puts("Heap boundaries, sweeping, marking, pacing and failures passed");
}
'''
with tempfile.TemporaryDirectory(prefix='native-managed-storage-') as temporary:
    root = Path(temporary)
    (root / 'runtime.ssa').write_text('\n'.join(bodies) + '\n')
    (root / 'observer.c').write_text(observer)
    for command in [[str(args.qbe.resolve()), '-o', str(root / 'runtime.s'), str(root / 'runtime.ssa')],
                    ['/usr/bin/cc', '-O2', str(root / 'runtime.s'), str(root / 'observer.c'), '-o', str(root / 'probe')],
                    [str(root / 'probe')]]:
        result = subprocess.run(command, capture_output=True, timeout=60)
        assert result.returncode == 0 and result.stderr == b'', result
print('Managed storage model, guarded pages and collection checks passed')
