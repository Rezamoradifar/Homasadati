// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

interface IHomaNetMembership {
    function User_Exist(address user) external view returns (string memory);
}

// Runtime contains a STOP followed by 1,000 packed addresses.
contract WalletDataPage {
    constructor(bytes memory packed) {
        bytes memory runtime = bytes.concat(hex"00", packed);
        assembly ("memory-safe") { return(add(runtime, 32), mload(runtime)) }
    }
}

contract AtlasWalletDirectory {
    string public constant name = "Atlas Wallet Directory";
    uint256 public constant walletCount = 3000;
    address public constant homaNet = 0xe3f781AeBE86f65f14f6cE54412Cb15CB86D4218;
    address[3] public pages;
    uint8 public loadedPages;
    error InvalidPage();
    error DataMismatch();
    error InvalidWalletId();
    error PageNotLoaded();
    event PageLoaded(uint256 indexed page, address data);
    function pageHash(uint256 page) public pure returns (bytes32) {
        if (page == 0) return 0xbbd012bcef7b66e718842a62ff12435ea19b005fc29e564f069114b86d62220d;
        if (page == 1) return 0x3efb1ae7e15bf7765d580a6aec7434db8063f83a644d594fb3dd852bc89856cf;
        if (page == 2) return 0x91a94af120bf3c565e6e13a77a7251790abf95ed16f061af10828802d9fc8a5d;
        revert InvalidPage();
    }
    function loadPage(uint256 page, bytes calldata packed) external {
        bytes32 expected = pageHash(page);
        if (packed.length != 20000 || keccak256(packed) != expected) revert DataMismatch();
        if (pages[page] != address(0)) return;
        address data = address(new WalletDataPage(packed));
        pages[page] = data;
        loadedPages++;
        emit PageLoaded(page, data);
    }
    function walletAt(uint256 id) public view returns (address account) {
        if (id == 0 || id > walletCount) revert InvalidWalletId();
        uint256 index = id - 1;
        address data = pages[index / 1000];
        if (data == address(0)) revert PageNotLoaded();
        uint256 offset = 1 + (index % 1000) * 20;
        assembly ("memory-safe") {
            extcodecopy(data, 0, offset, 20)
            account := shr(96, mload(0))
        }
    }
    function homaMembership(uint256 id) external view returns (string memory) {
        return IHomaNetMembership(homaNet).User_Exist(walletAt(id));
    }
}
