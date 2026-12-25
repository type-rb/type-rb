// Flat float64 matrices addressed by a computed row and column.
package main

import "fmt"

func fill(size, seed int) []float64 {
	var values []float64
	for index := 0; index < size*size; index++ {
		values = append(values, float64((index*seed)%97)/16.0)
	}
	return values
}

func product(left, right []float64, size int) []float64 {
	result := make([]float64, size*size)
	for row := 0; row < size; row++ {
		for middle := 0; middle < size; middle++ {
			factor := left[row*size+middle]
			for column := 0; column < size; column++ {
				result[row*size+column] = result[row*size+column] + factor*right[middle*size+column]
			}
		}
	}
	return result
}

func main() {
	size := 360
	result := product(fill(size, 31), fill(size, 57), size)
	total := 0.0
	for index := 0; index < size; index++ {
		total += result[index*size+index]
	}
	fmt.Println(int64(total * 256.0))
}
