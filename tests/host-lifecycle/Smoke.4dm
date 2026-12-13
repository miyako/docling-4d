//%attributes = {"invisible":true}
var $ignored; $started : Integer
var $parameter; $path : Text
var $request; $job : Object
var $requestFile; $pidFile; $source : 4D.File
var $folder : 4D.Folder
var HOST_StatusFile : 4D.File
var HOST_Phase : Text
var HOST_PreviousHandler : Text
$ignored:=Get database parameter(User param value; $parameter)
$requestFile:=File($parameter; fk posix path)
$request:=JSON Parse($requestFile.getText())
HOST_StatusFile:=File($request.status; fk posix path)
HOST_Phase:="probe setup"
HOST_PreviousHandler:=Method called on error(ek local)
ON ERR CALL("Host_error"; ek local)
Use (Storage)
	Storage.hostAsync:=New shared object("counts"; New shared object; "results"; New shared object; "probePath"; $request.callback)
End use
$source:=File($request.source; fk posix path)
$job:=cs.docling.Docling.new().convertAsync($source; Null; Formula(Host_probeDone($1)))
$folder:=Folder(Temporary folder; fk platform path).folder("docling-4d-"+$job.jobId)
$pidFile:=$folder.file("probe.pid")
$started:=Milliseconds
Repeat
	DELAY PROCESS(Current process; 6)
Until ($pidFile.exists | ((Milliseconds-$started)>15000))
If (Not($pidFile.exists))
	HOST_StatusFile.setText(JSON Stringify(New object("success"; False; "phase"; "stub did not start"; "job"; $job)))
	QUIT 4D
Else
	File($request.pidFile; fk posix path).setText($pidFile.getText())
	If ($request.failure)
		HOST_Phase:="intentional missing file"
		$path:=File("/nonexistent-docling-shutdown-probe"; fk posix path).getText()
	Else
		HOST_StatusFile.setText(JSON Stringify(New object("success"; True; "finished"; True; "phase"; "normal exit"; "compiled"; False)))
		ON ERR CALL(HOST_PreviousHandler; ek local)
		QUIT 4D
	End if
End if
