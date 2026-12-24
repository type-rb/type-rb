// Short-lived binary trees allocated beside one retained tree.
package main

import "fmt"

type Tree struct {
	left   *Tree
	right  *Tree
	weight int64
}

func (t *Tree) total() int64 {
	result := t.weight
	if t.left != nil {
		result += t.left.total()
	}
	if t.right != nil {
		result += t.right.total()
	}
	return result
}

func grow(depth, weight int64) *Tree {
	if depth == 0 {
		return &Tree{nil, nil, weight}
	}
	return &Tree{grow(depth-1, weight), grow(depth-1, weight+1), weight}
}

func main() {
	retained := grow(16, 1)
	var total int64
	for round := int64(0); round < 600; round++ {
		total = (total + grow(11, round%7).total()) % 1000000007
	}
	fmt.Println(total)
	fmt.Println(retained.total())
}
