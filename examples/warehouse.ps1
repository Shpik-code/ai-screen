# A small classic desktop app for the ai-screen demo: an order entry form (WinForms, English).
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
Add-Type -Namespace Native -Name Dpi -MemberDefinition '[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();'
[Native.Dpi]::SetProcessDPIAware() | Out-Null
[System.Threading.Thread]::CurrentThread.CurrentCulture = [System.Globalization.CultureInfo]::GetCultureInfo('en-US')
[System.Windows.Forms.Application]::EnableVisualStyles()

$font = New-Object System.Drawing.Font("Segoe UI", 11)
$form = New-Object System.Windows.Forms.Form
$form.Text = "Warehouse 1.0 - Order entry"
$form.StartPosition = "CenterScreen"
$form.ClientSize = New-Object System.Drawing.Size(1268, 853)
$form.Font = $font
$form.BackColor = [System.Drawing.Color]::FromArgb(240, 242, 247)

function Add-Field($label, $y, $text) {
    $l = New-Object System.Windows.Forms.Label
    $l.Text = $label; $l.Location = New-Object System.Drawing.Point(40, $y); $l.AutoSize = $true
    $t = New-Object System.Windows.Forms.TextBox
    $t.Location = New-Object System.Drawing.Point(220, ($y - 4)); $t.Size = New-Object System.Drawing.Size(420, 30)
    $t.AccessibleName = $label; $t.Text = $text
    $form.Controls.AddRange(@($l, $t)); return $t
}

$title = New-Object System.Windows.Forms.Label
$title.Text = "Order #1043"; $title.Font = New-Object System.Drawing.Font("Segoe UI Semibold", 18)
$title.Location = New-Object System.Drawing.Point(36, 24); $title.AutoSize = $true
$form.Controls.Add($title)

$customer = Add-Field "Customer" 100 ""
$item = Add-Field "Item" 150 ""
$qty = Add-Field "Quantity" 200 ""
$price = Add-Field "Unit price" 250 ""

$add = New-Object System.Windows.Forms.Button
$add.Text = "Add line"; $add.Location = New-Object System.Drawing.Point(220, 300); $add.Size = New-Object System.Drawing.Size(140, 38)
$save = New-Object System.Windows.Forms.Button
$save.Text = "Save order"; $save.Location = New-Object System.Drawing.Point(380, 300); $save.Size = New-Object System.Drawing.Size(140, 38)
$form.Controls.AddRange(@($add, $save))

$lines = New-Object System.Windows.Forms.ListBox
$lines.Location = New-Object System.Drawing.Point(40, 370); $lines.Size = New-Object System.Drawing.Size(1180, 300)
$lines.AccessibleName = "Order lines"; $lines.Font = New-Object System.Drawing.Font("Consolas", 12)
[void]$lines.Items.Add("USB-C Dock              2 x  89.00      178.00")
[void]$lines.Items.Add("4K Webcam               1 x 149.00      149.00")
$form.Controls.Add($lines)

$total = New-Object System.Windows.Forms.Label
$total.Text = "Total: 327.00"; $total.Font = New-Object System.Drawing.Font("Segoe UI Semibold", 16)
$total.Location = New-Object System.Drawing.Point(40, 700); $total.AutoSize = $true
$status = New-Object System.Windows.Forms.Label
$status.Text = "Draft"; $status.Location = New-Object System.Drawing.Point(40, 760); $status.AutoSize = $true
$status.ForeColor = [System.Drawing.Color]::DimGray
$form.Controls.AddRange(@($total, $status))

$script:sum = 327.0
$add.Add_Click({
    $q = [double]($qty.Text -replace ',', '.'); $p = [double]($price.Text -replace ',', '.')
    $line = "{0,-22}{1,3} x {2,6:N2}   {3,9:N2}" -f $item.Text, $q, $p, ($q * $p)
    [void]$lines.Items.Add($line)
    $script:sum += $q * $p
    $total.Text = "Total: {0:N2}" -f $script:sum
    $item.Text = ""; $qty.Text = ""; $price.Text = ""
})
$save.Add_Click({ $status.Text = "Order #1043 saved for " + $customer.Text; $status.ForeColor = [System.Drawing.Color]::SeaGreen })

[void]$form.ShowDialog()

