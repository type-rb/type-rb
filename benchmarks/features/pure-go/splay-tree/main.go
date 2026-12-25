// A top-down splay tree with steady insertion and removal of keyed nodes.
package main

import (
	"fmt"
	"strconv"
)

type Entry struct {
	key   int64
	label string
	left  *Entry
	right *Entry
}

func splay(root *Entry, key int64) *Entry {
	header := &Entry{}
	low, high, current := header, header, root
loop:
	for {
		switch {
		case key < current.key:
			child := current.left
			if child != nil && key < child.key {
				current.left = child.right
				child.right = current
				current = child
				child = current.left
			}
			if child == nil {
				break loop
			}
			high.left = current
			high = current
			current = child
		case key > current.key:
			child := current.right
			if child != nil && key > child.key {
				current.right = child.left
				child.left = current
				current = child
				child = current.right
			}
			if child == nil {
				break loop
			}
			low.right = current
			low = current
			current = child
		default:
			break loop
		}
	}
	low.right = current.left
	high.left = current.right
	current.left = header.right
	current.right = header.left
	return current
}

func insert(root *Entry, key int64) *Entry {
	top := splay(root, key)
	if top.key == key {
		return top
	}
	entry := &Entry{key: key, label: strconv.FormatInt(key, 10)}
	if key < top.key {
		entry.left = top.left
		entry.right = top
		top.left = nil
	} else {
		entry.right = top.right
		entry.left = top
		top.right = nil
	}
	return entry
}

func remove(root *Entry, key int64) *Entry {
	top := splay(root, key)
	if top.key != key {
		return top
	}
	left, right := top.left, top.right
	if left == nil {
		if right == nil {
			return top
		}
		return right
	}
	joined := splay(left, key)
	joined.right = right
	return joined
}

func main() {
	root := &Entry{key: 500000, label: "500000"}
	key := int64(1)
	var live []int64
	for index := 0; index < 8000; index++ {
		key = (key * 48271) % 2147483647
		live = append(live, key)
		root = insert(root, key)
	}
	var total int64
	for index := 0; index < 400000; index++ {
		slot := index % 8000
		root = remove(root, live[slot])
		key = (key * 48271) % 2147483647
		live[slot] = key
		root = insert(root, key)
		total = (total + root.key + int64(len(root.label))) % 1000000007
	}
	fmt.Println(total)
}
