//%attributes = {"invisible":true}
// JSON-safe description of a Docling result value for the host report.
#DECLARE($value : Variant)->$summary : Object
var $bytes : Blob
var $key : Text
var $item : Variant
var $items : Collection
var $valid : Boolean
Case of
	: (Value type($value)=Is text)
		$summary:=New object("type"; "text"; "length"; Length($value); "text"; Substring($value; 1; 4000))
	: (Value type($value)=Is BLOB)
		$bytes:=$value
		$summary:=New object("type"; "blob"; "size"; BLOB size($bytes); "magic"; New collection)
		If (BLOB size($bytes)>=4)
			$summary.magic:=New collection($bytes{0}; $bytes{1}; $bytes{2}; $bytes{3})
		End if
	: (Value type($value)=Is collection)
		$items:=New collection
		For each ($item; $value)
			$valid:=False
			If (Value type($item)=Is object)
				If ((Value type($item.input)=Is object) & (Value type($item.output)=Is object))
					If (OB Instance of($item.input; 4D.File))
						If (OB Instance of($item.output; 4D.File))
							$valid:=True
						End if
					End if
				End if
			End if
			If ($valid)
				$items.push(New object("input"; $item.input.fullName; "output"; $item.output.fullName; "exists"; $item.output.exists))
			Else
				$items.push(New object("invalid"; True))
			End if
		End for each
		$summary:=New object("type"; "collection"; "length"; $value.length; "items"; $items.orderBy("input asc"))
	: (Value type($value)=Is object)
		Case of
			: (OB Instance of($value; 4D.File))
				$summary:=New object("type"; "file"; "name"; $value.fullName; "exists"; $value.exists; "size"; 0)
				If ($value.exists)
					$summary.size:=$value.size
				End if
			: (OB Instance of($value; 4D.Blob))
				$bytes:=$value
				$summary:=New object("type"; "blob"; "size"; BLOB size($bytes); "magic"; New collection)
				If (BLOB size($bytes)>=4)
					$summary.magic:=New collection($bytes{0}; $bytes{1}; $bytes{2}; $bytes{3})
				End if
			Else
				$summary:=New object("type"; "object"; "keys"; OB Keys($value).orderBy(); "arrays"; New object)
				If (Value type($value.schema_name)=Is text)
					$summary.schema_name:=$value.schema_name
				End if
				For each ($key; $value)
					If (Value type($value[$key])=Is collection)
						$summary.arrays[$key]:=($value[$key].length>0)
					End if
				End for each
		End case
	Else
		$summary:=New object("type"; "none"; "valueType"; Value type($value))
End case
