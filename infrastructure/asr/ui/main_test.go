package main

import "testing"

func TestRomanizeMayaText(t *testing.T) {
	engine := newMayaRomanizer()
	if engine == nil {
		t.Fatal("Maya romanizer failed to initialize")
	}
	tests := []struct {
		name string
		in   string
		want string
	}{
		{
			name: "owner example",
			in:   "कल Nivra का release check करना",
			want: "Kal Nivra ka release check karna",
		},
		{
			name: "english passthrough",
			in:   "The EMI for your home loan is due by 12 October 2024.",
			want: "The EMI for your home loan is due by 12 October 2024.",
		},
		{
			name: "punctuation and digits",
			in:   "यह एक परीक्षण है, 2024।",
			want: "Yah ek parikshan hai, 2024.",
		},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			if got := romanizeMayaText(test.in, engine); got != test.want {
				t.Fatalf("romanizeMayaText(%q) = %q, want %q", test.in, got, test.want)
			}
		})
	}
}
