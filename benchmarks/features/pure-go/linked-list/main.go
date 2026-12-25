// Singly linked nodes built, reversed and filtered through pointer fields.
package main

import "fmt"

type Node struct {
	value     int64
	following *Node
}

func build(count, seed int64) *Node {
	var head *Node
	for index := int64(0); index < count; index++ {
		head = &Node{(index * seed) % 1000, head}
	}
	return head
}

func reverse(list *Node) *Node {
	var result *Node
	for list != nil {
		following := list.following
		list.following = result
		result = list
		list = following
	}
	return result
}

func keepBelow(list *Node, limit int64) *Node {
	var result *Node
	for ; list != nil; list = list.following {
		if list.value < limit {
			result = &Node{list.value, result}
		}
	}
	return result
}

func checksum(list *Node) int64 {
	var total int64
	for ; list != nil; list = list.following {
		total = (total*31 + list.value) % 1000003
	}
	return total
}

func main() {
	var total int64
	for round := int64(1); round <= 200; round++ {
		list := reverse(build(20000, round))
		total = (total + checksum(keepBelow(list, 500))) % 1000003
	}
	fmt.Println(total)
}
